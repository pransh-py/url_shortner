"""Revocation races and dependency failures through real isolated DB transactions."""

import asyncio
import subprocess
from uuid import uuid4

import pytest

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(("action", "expected"), [("logout", 401), ("suspend", 403)])
def test_committed_revocation_wins_over_waiting_mutation(
    session_lab, monkeypatch, action, expected
):
    from url_shortener.api import creation

    lab = session_lab

    async def scenario(app, client):
        session = await lab.signin(client, user_id=202)
        reached = asyncio.Event()
        original = creation.recheck_actor

        async def observed(*args, **kwargs):
            reached.set()
            return await original(*args, **kwargs)

        monkeypatch.setattr(creation, "recheck_actor", observed)
        with lab.observer.transaction():
            if action == "logout":
                lab.observer.execute(
                    "UPDATE identity.sessions SET revoked_at = clock_timestamp() "
                    "WHERE user_id = %s",
                    (session["user"]["id"],),
                )
            else:
                lab.observer.execute(
                    "UPDATE identity.users SET status = 'suspended' WHERE id = %s",
                    (session["user"]["id"],),
                )
            task = asyncio.create_task(
                client.post(
                    "/api/v1/links",
                    json={"url": "https://example.com/docs"},
                    headers={**lab.headers(session), "Idempotency-Key": str(uuid4())},
                )
            )
            await asyncio.wait_for(reached.wait(), 1)
            await asyncio.sleep(0.025)
            assert not task.done(), "Mutation must wait for the pending authority change."
        result = await asyncio.wait_for(task, 1)
        assert result.status_code == expected
        for table in ["links.links", "links.creation_requests", "links.creation_quotas"]:
            # Table names are this fixed list, never request data.
            assert lab.observer.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)

    lab.run(scenario)


def test_logout_waits_for_the_mutation_session_lock(session_lab):
    lab = session_lab

    async def scenario(app, client):
        session = await lab.signin(client)
        with lab.observer.transaction():
            lab.observer.execute("SELECT id FROM identity.sessions FOR SHARE")
            task = asyncio.create_task(
                client.post("/api/v1/auth/logout", headers=lab.headers(session))
            )
            await asyncio.sleep(0.05)
            assert not task.done()
        assert (await task).status_code == 204

    lab.run(scenario)


def test_provider_hang_is_bounded_and_does_not_own_database_connections(session_lab):
    lab = session_lab

    async def scenario(app, client):
        await lab.signin(client)
        pending = []
        browsers = []
        for _ in range(6):
            browser = lab.client(app)
            browsers.append(browser)
            start = await browser.get("/api/v1/auth/github/start")
            pending.append(lab.provider.authorize(start.headers["location"]))
        lab.provider.mode = "hang"
        tasks = [asyncio.create_task(b.get(url)) for b, url in zip(browsers, pending, strict=True)]
        try:
            async with asyncio.timeout(2):
                while app.management.state.github_provider.active != 5:
                    await asyncio.sleep(0.005)
                while not any(task.done() for task in tasks):
                    await asyncio.sleep(0.005)
            assert [task.result().status_code for task in tasks if task.done()] == [503]
            # pool_size includes connections still opening in the pool's background workers.
            async with asyncio.timeout(1):
                while True:
                    stats = app.management.state.pool.get_stats()
                    if stats["pool_available"] == stats["pool_size"]:
                        break
                    await asyncio.sleep(0.005)
            assert (await client.get("/api/v1/session")).status_code == 200
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for browser in browsers:
                await browser.aclose()
        assert app.management.state.github_provider.active == 0

    lab.run(scenario)


def test_limits_outage_preserves_attempt_and_live_session(session_lab):
    lab = session_lab

    async def scenario(app, client):
        await lab.signin(client)
        start = await client.get("/api/v1/auth/github/start")
        callback = lab.provider.authorize(start.headers["location"])
        name = lab.redis["limits"]["name"]
        subprocess.run(["docker", "pause", name], check=True, capture_output=True)
        try:
            assert (await client.get("/api/v1/auth/github/start")).status_code == 503
            assert (await client.get(callback)).status_code == 503
            assert (await client.get("/api/v1/session")).status_code == 200
            assert lab.observer.execute(
                "SELECT count(*) FROM identity.oauth_attempts"
            ).fetchone() == (1,)
        finally:
            subprocess.run(["docker", "unpause", name], check=True, capture_output=True)
        assert (await client.get(callback)).status_code == 302

    lab.run(scenario)


@pytest.mark.parametrize("mode", ["outage", "token-error", "malformed"])
def test_consumed_callback_failure_clears_cookie_and_keeps_current_session(session_lab, mode):
    lab = session_lab

    async def scenario(app, client):
        await lab.signin(client)
        start = await client.get("/api/v1/auth/github/start")
        callback = lab.provider.authorize(start.headers["location"])
        lab.provider.mode = mode
        failed = await client.get(callback)
        assert failed.status_code == (400 if mode == "token-error" else 503)
        assert client.cookies.get("__Host-oauth") is None
        assert (await client.get("/api/v1/session")).status_code == 200

    lab.run(scenario)


def test_sign_in_global_limit_preserves_the_first_attempt(session_lab):
    lab = session_lab

    async def scenario(app, client):
        first = await client.get("/api/v1/auth/github/start")
        assert first.status_code == 302
        async with lab.client(app) as other:
            rejected = await other.get("/api/v1/auth/github/start")
            assert rejected.status_code == 429
            assert int(rejected.headers["retry-after"]) >= 1
        callback = lab.provider.authorize(first.headers["location"])
        assert (await client.get(callback)).status_code == 302
        assert (await client.get("/api/v1/session")).status_code == 200

    lab.run(scenario, sign_in_rate_per_minute=1)


def test_activity_touch_skips_a_locked_session(session_lab):
    lab = session_lab

    async def scenario(app, client):
        await lab.signin(client)
        lab.observer.execute("UPDATE identity.sessions SET last_seen_at=now()-interval '6 min'")
        with lab.observer.transaction():
            lab.observer.execute("SELECT id FROM identity.sessions FOR SHARE")
            async with asyncio.timeout(0.4):
                assert (await client.get("/api/v1/session")).status_code == 200
            assert lab.observer.execute(
                "SELECT last_seen_at < now()-interval '5 min' FROM identity.sessions"
            ).fetchone() == (True,)
        assert (await client.get("/api/v1/session")).status_code == 200
        assert lab.observer.execute(
            "SELECT last_seen_at > now()-interval '1 min' FROM identity.sessions"
        ).fetchone() == (True,)

    lab.run(scenario)


def test_expired_attempt_and_duplicate_parameters_never_reach_provider(session_lab):
    lab = session_lab

    async def scenario(app, client):
        start = await client.get("/api/v1/auth/github/start")
        callback = lab.provider.authorize(start.headers["location"])
        duplicate = await client.get(callback + "&state=" + "x" * 43)
        assert duplicate.status_code == 400 and lab.provider.calls == 0
        assert lab.observer.execute("SELECT count(*) FROM identity.oauth_attempts").fetchone() == (
            1,
        )
        lab.observer.execute(
            "UPDATE identity.oauth_attempts SET created_at=now()-interval '20 min', "
            "expires_at=now()-interval '10 min'"
        )
        assert (await client.get(callback)).status_code == 400
        assert lab.provider.calls == 0

    lab.run(scenario)


def test_duplicate_session_cookies_and_fixture_headers_do_not_grant_authority(session_lab):
    lab = session_lab

    async def scenario(app, client):
        session = await lab.signin(client)
        token = client.cookies.get("__Host-session")
        path = f"/api/v1/links/{uuid4()}"
        duplicate = await client.get(
            path, headers={"Cookie": f"__Host-session={token}; __Host-session=" + "x" * 43}
        )
        assert duplicate.status_code == 401
        async with lab.client(app) as other:
            result = await other.get(
                path, headers={"X-Local-Fixture-User": "admin", "X-Local-Fixture-Key": "x" * 43}
            )
            assert result.status_code == 401
        assert session["user"] is not None

    lab.run(scenario)


def test_lowered_callback_budget_preserves_cookie_cleanup(session_lab):
    from url_shortener.identity.tokens import OAUTH_COOKIE

    async def scenario(apps, browser):
        started = await browser.get("/api/v1/auth/github/start")
        target = session_lab.provider.authorize(started.headers["location"])
        session_lab.provider.mode = "hang"
        result = await asyncio.wait_for(browser.get(target), timeout=0.9)
        assert result.status_code == 503
        assert result.json()["code"] == "dependency_unavailable"
        assert result.headers["referrer-policy"] == "no-referrer"
        assert "Max-Age=0" in result.headers["set-cookie"]
        assert OAUTH_COOKIE not in browser.cookies
        assert apps.management.state.github_provider.active == 0

    session_lab.run(scenario, callback_deadline=1)
