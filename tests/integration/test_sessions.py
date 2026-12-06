"""Session security through actual routes/transactions; provider is NOT GitHub."""

import asyncio
import hashlib
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest

pytestmark = pytest.mark.integration


def assert_cookie_policy(value, name):
    parts = [part.strip().lower() for part in value.split(";")]
    assert parts[0].startswith(name.lower() + "=")
    assert {"secure", "httponly", "samesite=lax", "path=/"} <= set(parts)
    assert not any(part.startswith("domain=") for part in parts)


def test_login_uses_single_use_hashed_browser_binding_and_secure_cookies(session_lab):
    lab = session_lab

    async def scenario(app, client):
        assert (await client.get("/api/v1/session")).json() == {"user": None, "csrf_token": None}
        start = await client.get("/api/v1/auth/github/start")
        assert start.status_code == 302
        assert_cookie_policy(start.headers["set-cookie"], "__Host-oauth")
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        nonce = client.cookies.get("__Host-oauth")
        stored = lab.observer.execute(
            "SELECT state_hash, nonce_hash FROM identity.oauth_attempts"
        ).fetchone()
        assert bytes(stored[0]) == hashlib.sha256(state.encode()).digest()
        assert bytes(stored[1]) == hashlib.sha256(nonce.encode()).digest()
        callback = lab.provider.authorize(start.headers["location"])
        async with lab.client(app) as thief:
            thief.cookies.set("__Host-oauth", "x" * 43, domain="app.localhost", path="/")
            assert (await thief.get(callback)).status_code == 400
        assert lab.observer.execute("SELECT count(*) FROM identity.oauth_attempts").fetchone() == (
            1,
        )
        finished = await client.get(callback)
        assert finished.status_code == 302 and finished.headers["location"] == "/"
        dashboard = await client.get(finished.headers["location"])
        assert dashboard.status_code == 200 and dashboard.headers["content-type"].startswith(
            "text/html"
        )
        for cookie in finished.headers.get_list("set-cookie"):
            assert_cookie_policy(cookie, cookie.split("=", 1)[0])
        assert client.cookies.get("__Host-oauth") is None
        summary = (await client.get("/api/v1/session")).json()
        assert summary["user"]["role"] == "admin"
        assert len(summary["csrf_token"]) == 43
        token_hash = hashlib.sha256(client.cookies.get("__Host-session").encode()).digest()
        assert lab.observer.execute(
            "SELECT count(*) FROM identity.sessions WHERE token_hash = %s", (token_hash,)
        ).fetchone() == (1,)
        assert (await client.get(callback)).status_code == 400
        assert lab.provider.calls == 2
        short = client.build_request("GET", lab.settings.short_origin + "/abc12345")
        assert "cookie" not in short.headers

    lab.run(scenario)


def test_concurrent_callback_only_establishes_one_session(session_lab):
    lab = session_lab

    async def scenario(app, client):
        start = await client.get("/api/v1/auth/github/start")
        callback = lab.provider.authorize(start.headers["location"])
        results = await asyncio.gather(client.get(callback), client.get(callback))
        assert sorted(response.status_code for response in results) == [302, 400]
        assert lab.observer.execute("SELECT count(*) FROM identity.sessions").fetchone() == (1,)
        assert lab.provider.calls == 2

    lab.run(scenario)


def test_disallowed_and_suspended_identities_cannot_create_a_session(session_lab):
    lab = session_lab

    async def scenario(app, client):
        for number in [303, 202]:
            if number == 202:
                lab.observer.execute(
                    "INSERT INTO identity.users (provider, provider_user_id, status) "
                    "VALUES ('github', 202, 'suspended')"
                )
            start = await client.get("/api/v1/auth/github/start")
            callback = lab.provider.authorize(start.headers["location"], user_id=number)
            response = await client.get(callback)
            assert response.status_code == 403
            assert client.cookies.get("__Host-oauth") is None
        assert lab.observer.execute("SELECT count(*) FROM identity.sessions").fetchone() == (0,)
        assert lab.observer.execute(
            "SELECT provider_user_id, status FROM identity.users"
        ).fetchall() == [(202, "suspended")]

    lab.run(scenario)


def test_all_mutations_require_origin_and_session_csrf(session_lab):
    lab = session_lab

    async def scenario(app, client):
        session = await lab.signin(client)
        checked = set()
        # FastAPI includes router wrappers; inspect the flattened operation map.
        for template, operations in app.management.openapi()["paths"].items():
            if template.startswith("/api/v1/public/"):
                continue
            for method in operations.keys() & {"post", "patch", "put", "delete"}:
                path = template.replace("{id}", str(uuid4()))
                no_origin = await client.request(
                    method, path, headers={"X-CSRF-Token": session["csrf_token"]}, json={}
                )
                assert no_origin.status_code == 403, (method, path)
                assert no_origin.json()["code"] == "origin_rejected"
                no_csrf = await client.request(
                    method, path, headers={"Origin": lab.settings.app_origin}, json={}
                )
                assert no_csrf.status_code == 403, (method, path)
                assert no_csrf.json()["code"] == "csrf_rejected"
                checked.add((method, template))
        assert ("post", "/api/v1/links") in checked
        assert ("delete", "/api/v1/links/{id}") in checked

    lab.run(scenario)


def test_sessions_enforce_link_ownership_and_logout_revokes_the_old_cookie(session_lab):
    lab = session_lab

    async def scenario(app, client):
        owner = await lab.signin(client, user_id=202)
        result = await client.post(
            "/api/v1/links",
            json={"url": "https://example.com/docs"},
            headers={**lab.headers(owner), "Idempotency-Key": str(uuid4())},
        )
        assert result.status_code == 201
        path = result.headers["location"]
        async with lab.client(app) as other:
            foreign = await lab.signin(other, user_id=101)
            for method in ["GET", "PATCH", "DELETE"]:
                response = await other.request(
                    method,
                    path,
                    headers={**lab.headers(foreign), "If-Match": '"1"'},
                    json={"state": "disabled"},
                )
                assert response.status_code == 404
        old = client.cookies.get("__Host-session")
        logout = await client.post("/api/v1/auth/logout", headers=lab.headers(owner))
        assert logout.status_code == 204
        assert_cookie_policy(logout.headers["set-cookie"], "__Host-session")
        assert client.cookies.get("__Host-session") is None
        replay = await client.get(path, headers={"Cookie": f"__Host-session={old}"})
        assert replay.status_code == 401
        assert (await client.get("/api/v1/session")).json()["user"] is None

    lab.run(scenario)


def test_sign_in_rotates_the_prior_session_and_csrf(session_lab):
    lab = session_lab

    async def scenario(app, client):
        old = await lab.signin(client)
        token_hash = hashlib.sha256(client.cookies.get("__Host-session").encode()).digest()
        fresh = await lab.signin(client)
        assert old["csrf_token"] != fresh["csrf_token"]
        assert lab.observer.execute(
            "SELECT revoked_at IS NOT NULL FROM identity.sessions WHERE token_hash = %s",
            (token_hash,),
        ).fetchone() == (True,)
        rejected = await client.post("/api/v1/auth/logout", headers=lab.headers(old))
        assert rejected.status_code == 403 and rejected.json()["code"] == "csrf_rejected"
        assert (await client.get("/api/v1/session")).json()["user"] is not None

    lab.run(scenario)


@pytest.mark.parametrize("expiry", ["idle", "absolute"])
def test_server_session_expiry_is_authoritative(session_lab, expiry):
    lab = session_lab

    async def scenario(app, client):
        await lab.signin(client)
        if expiry == "idle":
            lab.observer.execute(
                "UPDATE identity.sessions SET created_at = now() - interval '13 hours', "
                "last_seen_at = now() - interval '13 hours', "
                "absolute_expires_at = now() + interval '6 days'"
            )
        else:
            lab.observer.execute(
                "UPDATE identity.sessions SET created_at = now() - interval '8 days', "
                "absolute_expires_at = now() - interval '1 day'"
            )
        result = await client.get("/api/v1/session")
        assert result.status_code == 200 and result.json()["user"] is None

    lab.run(scenario)


def test_current_policy_demotes_and_revokes_removed_identity(session_lab):
    from url_shortener.config import ManagementSettings

    lab = session_lab

    async def scenario(app, client):
        await lab.signin(client)
        original = app.management.state.settings
        app.management.state.settings = ManagementSettings(
            _env_file=None,
            _secrets_dir=(),
            **{**original.model_dump(), "github_admin_ids": []},
        )
        assert (await client.get("/api/v1/session")).json()["user"]["role"] == "user"
        app.management.state.settings = ManagementSettings(
            _env_file=None,
            _secrets_dir=(),
            **{**original.model_dump(), "github_allowed_ids": [202], "github_admin_ids": []},
        )
        old_cookie = client.cookies.get("__Host-session")
        assert (await client.get("/api/v1/session")).json()["user"] is None
        app.management.state.settings = original
        result = await client.get(
            "/api/v1/session", headers={"Cookie": f"__Host-session={old_cookie}"}
        )
        assert result.json()["user"] is None

    lab.run(scenario)


def test_admin_suspend_revokes_sessions_and_reinstate_does_not_revive_them(session_lab):
    lab = session_lab

    async def scenario(app, owner_client):
        owner = await lab.signin(owner_client, user_id=202)
        async with lab.client(app) as admin_client:
            admin = await lab.signin(admin_client, user_id=101)
            owner_path = f"/api/v1/admin/users/{owner['user']['id']}"
            for _ in range(2):
                suspended = await admin_client.post(
                    owner_path + "/suspend", headers=lab.headers(admin)
                )
                assert suspended.status_code == 204
            denied = await owner_client.get("/api/v1/session")
            assert denied.status_code == 403 and denied.json()["code"] == "account_suspended"
            assert (
                await admin_client.post(owner_path + "/reinstate", headers=lab.headers(admin))
            ).status_code == 204
            assert (await owner_client.get("/api/v1/session")).json()["user"] is None
            self_path = f"/api/v1/admin/users/{admin['user']['id']}/suspend"
            assert (
                await admin_client.post(self_path, headers=lab.headers(admin))
            ).status_code == 409

    lab.run(scenario)
