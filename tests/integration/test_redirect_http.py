"""Public redirect decisions on the short host without following destinations."""

import socket
from uuid import uuid4

import httpx
import pytest

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    ("state", "expired", "expected"),
    [
        ("active", False, 302),
        ("disabled", False, 410),
        ("blocked", False, 404),
        ("deleted", False, 404),
        ("active", True, 410),
    ],
)
def test_redirect_get_head_state_and_headers(api_lab, state, expired, expected):
    async def scenario(app, client):
        created = await client.post(
            "/api/v1/links",
            json={"url": "https://example.com/docs"},
            headers={"Idempotency-Key": str(uuid4())},
        )
        assert created.status_code == 201
        code = created.json()["code"]
        api_lab.observer.execute(
            "UPDATE links.links SET state=%s, "
            "target_url=CASE WHEN %s='deleted' THEN NULL ELSE target_url END, "
            "expires_at=CASE WHEN %s THEN clock_timestamp()-interval '1 second' "
            "ELSE NULL END WHERE code=%s",
            (state, state, expired, code),
        )
        url = f"{api_lab.settings.short_origin}/{code}"
        get = await client.send(httpx.Request("GET", url))
        head = await client.send(httpx.Request("HEAD", url))
        assert get.status_code == head.status_code == expected
        assert get.headers["cache-control"] == head.headers["cache-control"] == "no-store"
        assert head.content == b""
        if expected == 302:
            assert get.headers["location"] == head.headers["location"] == "https://example.com/docs"
            assert get.headers["referrer-policy"] == "no-referrer"
        else:
            assert "location" not in get.headers
            assert get.headers["content-type"].startswith("application/problem+json")
        await api_lab.idle(app)

    api_lab.run(scenario)


def test_short_and_management_surfaces_are_separate(api_lab):
    async def scenario(app, client):
        short = api_lab.settings.short_origin
        assert (await client.send(httpx.Request("GET", f"{short}/api/v1/links"))).status_code == 404
        assert (await client.get("/aaaaaaaa")).status_code == 404
        assert (await client.get("/livez")).status_code == 200
        assert (await client.send(httpx.Request("GET", f"{short}/livez"))).status_code == 200
        unknown = await client.send(httpx.Request("GET", f"{short}/zzzzzzzz"))
        assert unknown.status_code == 404

    api_lab.run(scenario)


def test_bad_code_is_404_without_database_access_but_valid_code_needs_database(api_lab):
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]

        async def scenario(app, client):
            short = api_lab.settings.short_origin
            bad = await client.send(httpx.Request("GET", f"{short}/INVALID"))
            assert bad.status_code == 404
            valid = await client.send(httpx.Request("GET", f"{short}/zzzzzzzz"))
            assert valid.status_code == 503
            assert valid.headers["retry-after"] == "1"
            assert app.redirect.state.admission["redirect"] == 0

        api_lab.run(scenario, pg_port=port, wait_for_pools=False)
