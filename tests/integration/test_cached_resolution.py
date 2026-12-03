"""Real Redis/PostgreSQL exercise the cache races, bounds and cancellation behavior."""

import asyncio
import json
import subprocess
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest

from url_shortener.redirector.resolver import Resolver

pytestmark = pytest.mark.integration


async def create(client):
    response = await client.post(
        "/api/v1/links",
        json={"url": "https://example.com/docs"},
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert response.status_code == 201
    return response.json()


async def public(client, lab, code):
    return await client.send(httpx.Request("GET", f"{lab.settings.short_origin}/{code}"))


def test_hits_do_not_renew_freshness_corrupt_data_misses_and_unknown_is_not_cached(api_lab):
    async def scenario(app, client):
        link = await create(client)
        key = "link:v1:" + link["code"]
        assert (await public(client, api_lab, link["code"])).status_code == 302
        raw = await app.redirect.state.redis_cache.get(key)
        assert raw is not None
        lifetime = await app.redirect.state.redis_cache.pttl(key)
        assert 0 < lifetime <= 60000
        reads = app.redirect.state.metrics["source_reads"]
        assert (await public(client, api_lab, link["code"])).status_code == 302
        assert await app.redirect.state.redis_cache.get(key) == raw
        assert app.redirect.state.metrics["source_reads"] == reads
        await app.redirect.state.redis_cache.set(key, b'{"corrupt":true}')
        assert (await public(client, api_lab, link["code"])).status_code == 302
        assert app.redirect.state.metrics["cache_invalid"] == 1
        assert (await public(client, api_lab, "zzzzzzzz")).status_code == 404
        assert await app.redirect.state.redis_cache.get("link:v1:zzzzzzzz") is None
        await api_lab.idle(app)

    api_lab.run(scenario)


def test_warm_cache_survives_locked_database_and_cold_lookup_is_bounded(api_lab):
    async def scenario(app, client):
        link = await create(client)
        assert (await public(client, api_lab, link["code"])).status_code == 302
        reads = app.redirect.state.metrics["source_reads"]
        with api_lab.observer.transaction():
            api_lab.observer.execute("LOCK TABLE links.links IN ACCESS EXCLUSIVE MODE")
            assert (await public(client, api_lab, link["code"])).status_code == 302
            assert app.redirect.state.metrics["source_reads"] == reads
            await app.redirect.state.redis_cache.delete("link:v1:" + link["code"])
            begin = time.monotonic()
            assert (await public(client, api_lab, link["code"])).status_code == 503
            assert time.monotonic() - begin < 1.2
        await api_lab.idle(app)

    api_lab.run(scenario)


def test_expiry_clips_freshness_and_expired_links_can_be_negative_cached(api_lab):
    async def scenario(app, client):
        link = await create(client)
        expiry = datetime.now(UTC) + timedelta(seconds=20)
        api_lab.observer.execute(
            "UPDATE links.links SET expires_at=%s WHERE id=%s", (expiry, link["id"])
        )
        assert (await public(client, api_lab, link["code"])).status_code == 302
        cached = json.loads(await app.redirect.state.redis_cache.get("link:v1:" + link["code"]))
        assert datetime.fromisoformat(cached["valid_until"]) == expiry
        app.redirect.state.resolver.clock = lambda: expiry.timestamp() + 1
        assert (await public(client, api_lab, link["code"])).status_code == 410
        reads = app.redirect.state.metrics["source_reads"]
        assert (await public(client, api_lab, link["code"])).status_code == 410
        assert app.redirect.state.metrics["source_reads"] == reads

    api_lab.run(scenario)


def test_late_old_fill_after_disable_is_only_used_until_anchored_deadline(api_lab, monkeypatch):
    original = Resolver._read_source

    async def scenario(app, client):
        link = await create(client)
        selected, release = asyncio.Event(), asyncio.Event()

        async def paused(self, code):
            record = await original(self, code)
            selected.set()
            await release.wait()
            return record

        monkeypatch.setattr(Resolver, "_read_source", paused)
        old_read = asyncio.create_task(public(client, api_lab, link["code"]))
        await selected.wait()
        changed = await client.patch(
            f"/api/v1/links/{link['id']}", json={"state": "disabled"}, headers={"If-Match": '"1"'}
        )
        assert changed.status_code == 200
        commit_upper = time.time()
        release.set()
        assert (await old_read).status_code == 302  # permitted bounded propagation window
        cached = json.loads(await app.redirect.state.redis_cache.get("link:v1:" + link["code"]))
        deadline = datetime.fromisoformat(cached["valid_until"]).timestamp()
        assert deadline <= commit_upper + 61
        monkeypatch.setattr(Resolver, "_read_source", original)
        app.redirect.state.resolver.clock = lambda: deadline - 0.001
        reads = app.redirect.state.metrics["source_reads"]
        assert (await public(client, api_lab, link["code"])).status_code == 302
        assert app.redirect.state.metrics["source_reads"] == reads
        app.redirect.state.resolver.clock = lambda: deadline
        assert (await public(client, api_lab, link["code"])).status_code == 410
        await api_lab.idle(app)

    api_lab.run(scenario)


def test_all_four_lifecycle_actions_invalidate_after_commit_and_failure_is_optional(api_lab):
    async def scenario(app, client):
        link = await create(client)
        path = f"/api/v1/links/{link['id']}"
        admin_path = f"/api/v1/admin/links/{link['id']}"
        key = "link:v1:" + link["code"]
        actions = [
            ("PATCH", path, {"state": "disabled"}, "owner"),
            ("POST", admin_path + "/block", None, "admin"),
            ("POST", admin_path + "/unblock", None, "admin"),
            ("DELETE", path, None, "owner"),
        ]
        for version, (method, target, body, actor) in enumerate(actions, start=1):
            await public(client, api_lab, link["code"])
            assert await app.redirect.state.redis_cache.exists(key)
            response = await client.request(
                method,
                target,
                json=body,
                headers={"If-Match": f'"{version}"', "X-Local-Fixture-User": actor},
            )
            assert response.status_code == (204 if method == "DELETE" else 200)
            assert not await app.redirect.state.redis_cache.exists(key)
        second = await create(client)
        await public(client, api_lab, second["code"])
        name = api_lab.redis["cache"]["name"]
        await asyncio.to_thread(
            subprocess.run, ["docker", "pause", name], check=True, capture_output=True
        )
        try:
            response = await client.patch(
                f"/api/v1/links/{second['id']}",
                json={"state": "disabled"},
                headers={"If-Match": '"1"'},
            )
            assert response.status_code == 200 and response.json()["version"] == 2
            assert app.management.state.metrics["invalidation_failures"] == 1
        finally:
            await asyncio.to_thread(
                subprocess.run, ["docker", "unpause", name], check=True, capture_output=True
            )
        assert api_lab.observer.execute(
            "SELECT state FROM links.links WHERE id=%s", (second["id"],)
        ).fetchone() == ("disabled",)

    api_lab.run(scenario)


def test_cache_closed_at_startup_and_paused_at_runtime_fall_back(api_lab):
    async def closed(app, client):
        link = await create(client)
        assert (await public(client, api_lab, link["code"])).status_code == 302
        assert app.redirect.state.metrics["cache_errors"] >= 1

    api_lab.run(closed, redis_cache_port=1)

    async def paused(app, client):
        link = await create(client)
        name = api_lab.redis["cache"]["name"]
        await asyncio.to_thread(
            subprocess.run, ["docker", "pause", name], check=True, capture_output=True
        )
        try:
            for _ in range(6):
                assert (await public(client, api_lab, link["code"])).status_code == 302
            assert app.redirect.state.metrics["cache_errors"] == 5
            assert app.redirect.state.metrics["breaker_skips"] > 0
            assert app.management.state.limits_guard.failures == 0
        finally:
            await asyncio.to_thread(
                subprocess.run, ["docker", "unpause", name], check=True, capture_output=True
            )
        await api_lab.idle(app)

    api_lab.run(paused)


def test_fifty_same_code_share_one_source_and_one_cancel_does_not_cancel_others(
    api_lab, monkeypatch
):
    original = Resolver._read_source

    async def scenario(app, client):
        link = await create(client)
        selected, release = asyncio.Event(), asyncio.Event()

        async def paused(self, code):
            record = await original(self, code)
            selected.set()
            await release.wait()
            return record

        monkeypatch.setattr(Resolver, "_read_source", paused)
        tasks = [asyncio.create_task(public(client, api_lab, link["code"])) for _ in range(50)]
        await selected.wait()
        for _ in range(100):
            if app.redirect.state.resolver.flights[link["code"]].waiters == 50:
                break
            await asyncio.sleep(0.001)
        assert app.redirect.state.resolver.flights[link["code"]].waiters == 50
        tasks[0].cancel()
        with pytest.raises(asyncio.CancelledError):
            await tasks[0]
        release.set()
        assert all(r.status_code == 302 for r in await asyncio.gather(*tasks[1:]))
        assert app.redirect.state.metrics["source_reads"] == 1
        assert not app.redirect.state.resolver.flights
        await api_lab.idle(app)

    api_lab.run(scenario)


def test_last_cancel_releases_a_real_blocked_query_pool_and_flight(api_lab):
    async def scenario(app, client):
        link = await create(client)
        with api_lab.observer.transaction():
            api_lab.observer.execute("LOCK TABLE links.links IN ACCESS EXCLUSIVE MODE")
            task = asyncio.create_task(public(client, api_lab, link["code"]))
            try:
                blocked = False
                for _ in range(50):
                    api_lab.observer.execute("SELECT pg_stat_clear_snapshot()")
                    blocked = api_lab.observer.execute(
                        "SELECT EXISTS(SELECT FROM pg_stat_activity "
                        "WHERE datname=current_database() "
                        "AND application_name='urlshort-redirect' AND wait_event_type='Lock')"
                    ).fetchone()[0]
                    if blocked:
                        break
                    await asyncio.sleep(0.002)
                assert blocked
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        await api_lab.idle(app)
        assert not app.redirect.state.resolver.flights

    api_lab.run(scenario)


def test_three_hundred_distinct_codes_have_bounded_pool_queue_and_admission(api_lab):
    async def scenario(app, client):
        # A gate keeps the admitted requests present while we inspect the bounds.
        original = app.redirect.state.resolver._read_source
        release = asyncio.Event()

        async def delayed(code):
            await release.wait()
            return await original(code)

        app.redirect.state.resolver._read_source = delayed
        tasks = [
            asyncio.create_task(public(client, api_lab, f"{number:08d}")) for number in range(300)
        ]
        await asyncio.sleep(0.1)
        assert len(app.redirect.state.resolver.flights) <= 200
        assert app.redirect.state.admission["redirect"] == 200
        assert app.redirect.state.metrics["admission_rejects"] >= 100
        with api_lab.observer.transaction():
            api_lab.observer.execute("LOCK TABLE links.links IN ACCESS EXCLUSIVE MODE")
            release.set()
            await asyncio.sleep(0.03)
            stats = app.redirect.state.redirect_pool.get_stats()
            assert stats["pool_size"] <= 10 and stats.get("requests_waiting", 0) <= 50
            results = await asyncio.gather(*tasks)
            assert all(result.status_code == 503 for result in results)
        await api_lab.idle(app)
        assert not app.redirect.state.resolver.flights

    api_lab.run(scenario)


@pytest.mark.parametrize("always_overdue", [False, True])
def test_overdue_source_is_retried_once_without_renewing_an_old_read(
    api_lab, monkeypatch, always_overdue
):
    original = Resolver._read_source

    async def scenario(app, client):
        link = await create(client)
        clock = [time.time()]
        app.redirect.state.resolver.clock = lambda: clock[0]
        calls = 0

        async def late(self, code):
            nonlocal calls
            result = await original(self, code)
            calls += 1
            if calls == 1 or always_overdue:
                clock[0] += 61
            return result

        monkeypatch.setattr(Resolver, "_read_source", late)
        result = await public(client, api_lab, link["code"])
        assert result.status_code == (503 if always_overdue else 302)
        assert calls == 2
        assert app.redirect.state.metrics["source_overdue"] == (2 if always_overdue else 1)
        await api_lab.idle(app)

    api_lab.run(scenario)


def test_new_waiter_cannot_inherit_cancellation_during_old_flight_teardown(api_lab, monkeypatch):
    original = Resolver._read_source

    async def scenario(app, client):
        link = await create(client)
        selected, tearing_down, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        calls = 0

        async def slow_teardown(self, code):
            nonlocal calls
            record = await original(self, code)
            calls += 1
            if calls == 1:
                selected.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    tearing_down.set()
                    await release.wait()
                    raise
            return record

        monkeypatch.setattr(Resolver, "_read_source", slow_teardown)
        first = asyncio.create_task(public(client, api_lab, link["code"]))
        await selected.wait()
        first.cancel()
        await tearing_down.wait()
        second = asyncio.create_task(public(client, api_lab, link["code"]))
        try:
            await asyncio.sleep(0.05)
        finally:
            release.set()
        results = await asyncio.gather(first, second, return_exceptions=True)
        print("new request during old lookup teardown:", type(results[1]).__name__)
        assert isinstance(results[0], asyncio.CancelledError)
        assert isinstance(results[1], httpx.Response), type(results[1]).__name__
        assert results[1].status_code in {302, 503}
        await api_lab.idle(app)
        assert not app.redirect.state.resolver.flights

    api_lab.run(scenario)


def test_shared_source_shutdown_returns_503_to_an_uncancelled_waiter(api_lab, monkeypatch):
    original = Resolver._read_source

    async def scenario(app, client):
        link = await create(client)
        selected = asyncio.Event()

        async def paused(self, code):
            record = await original(self, code)
            selected.set()
            await asyncio.Event().wait()
            return record

        monkeypatch.setattr(Resolver, "_read_source", paused)
        waiter = asyncio.create_task(public(client, api_lab, link["code"]))
        await selected.wait()
        await app.redirect.state.resolver.close()
        result = await asyncio.gather(waiter, return_exceptions=True)
        print("uncancelled request during shared-source shutdown:", type(result[0]).__name__)
        assert isinstance(result[0], httpx.Response), type(result[0]).__name__
        assert result[0].status_code == 503
        await api_lab.idle(app)
        assert not app.redirect.state.resolver.flights

    api_lab.run(scenario)
