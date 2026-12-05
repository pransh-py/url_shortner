"""Creation is a durable transaction, including replay after an unseen response."""

import asyncio
from uuid import uuid4

import httpx
import pytest

import url_shortener.storage.links as storage

pytestmark = pytest.mark.integration
BODY = {"url": "https://example.com/Docs?b=2&a=1#Frag"}


def counts(lab):
    return tuple(
        lab.observer.execute(f"SELECT count(*) FROM links.{table}").fetchone()[0]
        for table in ("links", "creation_requests")
    )


def test_creation_receipt_and_ownership_headers(api_lab):
    async def scenario(app, client):
        key = str(uuid4())
        first = await client.post("/api/v1/links", json=BODY, headers={"Idempotency-Key": key})
        assert first.status_code == 201, first.text
        body = first.json()
        assert set(body) == {
            "id",
            "code",
            "short_url",
            "url",
            "state",
            "expires_at",
            "is_expired",
            "version",
            "created_at",
        }
        assert body["url"] == BODY["url"] and body["state"] == "active" and body["version"] == 1
        assert first.headers["etag"] == '"1"'
        assert first.headers["location"] == f"/api/v1/links/{body['id']}"
        assert first.headers["cache-control"] == "no-store"
        retry = await client.post("/api/v1/links", json=BODY, headers={"Idempotency-Key": key})
        assert retry.status_code == 201 and retry.json() == body
        assert retry.headers["idempotent-replayed"] == "true"
        reused = await client.post(
            "/api/v1/links",
            json={"url": "https://example.com/changed"},
            headers={"Idempotency-Key": key},
        )
        assert reused.status_code == 422 and reused.json()["code"] == "idempotency_key_reused"

    api_lab.run(scenario)
    assert counts(api_lab) == (1, 1)
    assert api_lab.observer.execute(
        "SELECT created_count FROM links.creation_quotas"
    ).fetchall() == [(1,)]


def test_terminal_validation_is_saved_without_quota(api_lab):
    async def scenario(app, client):
        key = str(uuid4())
        first = await client.post(
            "/api/v1/links", json={"url": 123}, headers={"Idempotency-Key": key}
        )
        retry = await client.post(
            "/api/v1/links",
            content=b'{ "url" : 123 }',
            headers={"Idempotency-Key": key, "Content-Type": "application/json"},
        )
        assert first.status_code == retry.status_code == 422
        assert retry.json() == first.json() and retry.headers["idempotent-replayed"] == "true"

    api_lab.run(scenario)
    assert counts(api_lab) == (0, 1)
    assert api_lab.observer.execute("SELECT count(*) FROM links.creation_quotas").fetchone() == (0,)


def test_loss_after_commit_replays_the_same_result(api_lab):
    async def scenario(app, client):
        key = str(uuid4())
        saved = []

        async def drop_response(scope, receive, send):
            async def discard(message):
                saved.append(message)

            await app.management(scope, receive, discard)
            raise OSError("simulated transport loss after the application finished")

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=drop_response),
            base_url=api_lab.settings.app_origin,
            headers=client.headers,
        ) as dropped:
            with pytest.raises(OSError):
                await dropped.post("/api/v1/links", json=BODY, headers={"Idempotency-Key": key})
        import json

        original = json.loads(b"".join(m.get("body", b"") for m in saved))
        assert saved[0]["status"] == 201
        retry = await client.post("/api/v1/links", json=BODY, headers={"Idempotency-Key": key})
        assert retry.status_code == 201 and retry.json() == original

    api_lab.run(scenario)
    assert counts(api_lab) == (1, 1)
    assert api_lab.observer.execute(
        "SELECT created_count FROM links.creation_quotas"
    ).fetchone() == (1,)


def test_ten_simultaneous_duplicates_create_once(api_lab):
    async def scenario(app, client):
        key = str(uuid4())
        results = await asyncio.gather(
            *[
                client.post("/api/v1/links", json=BODY, headers={"Idempotency-Key": key})
                for _ in range(10)
            ]
        )
        assert all(r.status_code in (201, 409) for r in results), [r.status_code for r in results]
        bodies = [r.json() for r in results if r.status_code == 201]
        assert bodies and all(value == bodies[0] for value in bodies)
        assert app.management.state.admission["management"] == 0

    api_lab.run(scenario)
    assert counts(api_lab) == (1, 1)
    assert api_lab.observer.execute(
        "SELECT created_count FROM links.creation_quotas"
    ).fetchone() == (1,)


@pytest.mark.parametrize("exhausted", [False, True])
def test_collisions_preserve_original_and_rollback_exhaustion(api_lab, monkeypatch, exhausted):
    api_lab.observer.execute(
        "INSERT INTO links.links(code,owner_id,target_url) VALUES ('aaaaaaaa',%s,'https://example.com/original')",
        (api_lab.actors["other"],),
    )
    choices = iter(["aaaaaaaa"] * (5 if exhausted else 4) + ["bbbbbbbb"])
    monkeypatch.setattr(storage, "generate_code", lambda: next(choices))

    async def scenario(app, client):
        result = await client.post(
            "/api/v1/links", json=BODY, headers={"Idempotency-Key": str(uuid4())}
        )
        assert result.status_code == (503 if exhausted else 201), result.text
        if not exhausted:
            assert result.json()["code"] == "bbbbbbbb"

    api_lab.run(scenario)
    assert counts(api_lab) == ((1, 0) if exhausted else (2, 1))
    assert api_lab.observer.execute(
        "SELECT target_url FROM links.links WHERE code='aaaaaaaa'"
    ).fetchone() == ("https://example.com/original",)
    assert api_lab.observer.execute("SELECT count(*) FROM links.creation_quotas").fetchone() == (
        (0,) if exhausted else (1,)
    )


@pytest.mark.parametrize(
    ("settings", "code"),
    [
        ({"daily_creation_limit": 2}, "daily_quota_exceeded"),
        ({"creation_rate_per_minute": 2}, "creation_rate_exceeded"),
    ],
)
def test_creation_allowances_do_not_write_rejected_links(api_lab, settings, code):
    async def scenario(app, client):
        results = [
            await client.post("/api/v1/links", json=BODY, headers={"Idempotency-Key": str(uuid4())})
            for _ in range(3)
        ]
        assert [r.status_code for r in results] == [201, 201, 429]
        assert results[2].json()["code"] == code
        assert int(results[2].headers["retry-after"]) >= 1

    api_lab.run(scenario, **settings)
    assert counts(api_lab) == (2, 2)
    assert api_lab.observer.execute(
        "SELECT created_count FROM links.creation_quotas"
    ).fetchone() == (2,)


def test_only_key_lock_timeout_is_409(api_lab):
    key = uuid4()
    with api_lab.observer.transaction():
        api_lab.observer.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
            (f"creation:{api_lab.actors['owner']}:{key}",),
        )

        async def scenario(app, client):
            result = await client.post(
                "/api/v1/links", json=BODY, headers={"Idempotency-Key": str(key)}
            )
            assert result.status_code == 409, result.text
            assert result.json()["code"] == "idempotency_in_progress"
            assert result.headers["retry-after"] == "1"
            await api_lab.idle(app)

        api_lab.run(scenario)
    assert counts(api_lab) == (0, 0)


def test_quota_row_timeout_is_503_and_rolls_back(api_lab):
    api_lab.observer.execute(
        "INSERT INTO links.creation_quotas(owner_id,utc_day,created_count) "
        "VALUES (%s,(clock_timestamp() AT TIME ZONE 'UTC')::date,0)",
        (api_lab.actors["owner"],),
    )
    with api_lab.observer.transaction():
        api_lab.observer.execute("SELECT * FROM links.creation_quotas FOR UPDATE")

        async def scenario(app, client):
            result = await client.post(
                "/api/v1/links", json=BODY, headers={"Idempotency-Key": str(uuid4())}
            )
            assert result.status_code == 503, result.text
            await api_lab.idle(app)

        api_lab.run(scenario)
    assert counts(api_lab) == (0, 0)
    assert api_lab.observer.execute(
        "SELECT created_count FROM links.creation_quotas"
    ).fetchone() == (0,)


def test_limits_outage_fails_new_creations_but_not_known_replays(api_lab):
    import subprocess

    async def scenario(app, client):
        key = str(uuid4())
        first = await client.post("/api/v1/links", json=BODY, headers={"Idempotency-Key": key})
        assert first.status_code == 201
        container = api_lab.redis["limits"]["name"]
        subprocess.run(["docker", "pause", container], check=True, capture_output=True)
        try:
            failed = await client.post(
                "/api/v1/links", json=BODY, headers={"Idempotency-Key": str(uuid4())}
            )
            assert failed.status_code == 503
            retry = await client.post("/api/v1/links", json=BODY, headers={"Idempotency-Key": key})
            assert retry.status_code == 201 and retry.json() == first.json()
            await api_lab.idle(app)
        finally:
            subprocess.run(["docker", "unpause", container], check=True, capture_output=True)

    api_lab.run(scenario)
    assert counts(api_lab) == (1, 1)


def test_http_boundaries_and_suspended_identity(api_lab):
    async def scenario(app, client):
        assert (await client.get("/api/v1/unknown")).status_code == 404
        unknown = await client.get("/livez", headers={"Host": "unknown.localhost:8000"})
        assert unknown.status_code == 404 and unknown.headers["content-type"].startswith(
            "application/problem+json"
        )
        missing = await client.post("/api/v1/links", json=BODY)
        assert missing.status_code == 400 and missing.json()["code"] == "invalid_idempotency_key"
        malformed = await client.post(
            "/api/v1/links",
            content=b'{"x":1e400}',
            headers={"Idempotency-Key": str(uuid4()), "Content-Type": "application/json"},
        )
        assert malformed.status_code == 400
        api_lab.observer.execute(
            "UPDATE identity.users SET status='suspended' WHERE id=%s", (api_lab.actors["owner"],)
        )
        denied = await client.post(
            "/api/v1/links", json=BODY, headers={"Idempotency-Key": str(uuid4())}
        )
        assert denied.status_code == 403
        assert "x-request-id" in denied.headers and denied.headers["cache-control"] == "no-store"

    api_lab.run(scenario)
    assert counts(api_lab) == (0, 0)


def test_client_cancellation_rolls_back_and_releases_pool_and_admission(api_lab):
    async def scenario(app, client):
        api_lab.observer.execute(
            "INSERT INTO links.creation_quotas(owner_id,utc_day,created_count) "
            "VALUES (%s,(clock_timestamp() AT TIME ZONE 'UTC')::date,0)",
            (api_lab.actors["owner"],),
        )
        with api_lab.observer.transaction():
            api_lab.observer.execute("SELECT * FROM links.creation_quotas FOR UPDATE")
            task = asyncio.create_task(
                client.post("/api/v1/links", json=BODY, headers={"Idempotency-Key": str(uuid4())})
            )
            try:
                blocked = False
                for _ in range(40):
                    api_lab.observer.execute("SELECT pg_stat_clear_snapshot()")
                    blocked = api_lab.observer.execute(
                        "SELECT EXISTS (SELECT FROM pg_stat_activity "
                        "WHERE datname=current_database() "
                        "AND pid <> pg_backend_pid() AND wait_event_type='Lock' "
                        "AND query LIKE '%%INSERT INTO links.creation_quotas%%')"
                    ).fetchone()[0]
                    if blocked:
                        break
                    await asyncio.sleep(0.005)
                assert blocked, "creation did not reach the intentionally locked quota row"
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        await api_lab.idle(app)

    api_lab.run(scenario)
    assert counts(api_lab) == (0, 0)
    assert api_lab.observer.execute(
        "SELECT created_count FROM links.creation_quotas"
    ).fetchone() == (0,)


def test_twenty_concurrent_distinct_keys_for_one_owner(api_lab):
    async def scenario(app, client):
        keys = [str(uuid4()) for _ in range(20)]
        replies = await asyncio.gather(
            *[
                client.post("/api/v1/links", json=BODY, headers={"Idempotency-Key": key})
                for key in keys
            ]
        )
        successful = sum(reply.status_code == 201 for reply in replies)
        assert all(reply.status_code in {201, 503} for reply in replies)
        for reply in replies:
            if reply.status_code == 503:
                assert reply.headers["content-type"].startswith("application/problem+json")
                assert reply.headers["retry-after"] == "1"
                assert reply.json()["code"] == "dependency_unavailable"
        assert counts(api_lab) == (successful, successful)
        quota = api_lab.observer.execute(
            "SELECT coalesce(sum(created_count),0) FROM links.creation_quotas"
        ).fetchone()[0]
        assert quota == successful
        print(f"first-wave creation results: {successful} created, {20 - successful} retryable 503")
        print(
            "first-wave unavailable causes:",
            {
                key: value
                for key, value in app.management.state.metrics.items()
                if key.startswith("unavailable_")
            },
        )
        for key, reply in zip(keys, replies, strict=True):
            if reply.status_code == 503:
                for _ in range(3):
                    reply = await client.post(
                        "/api/v1/links", json=BODY, headers={"Idempotency-Key": key}
                    )
                    if reply.status_code == 201:
                        break
                    assert reply.status_code == 503
                assert reply.status_code == 201
        await api_lab.idle(app)

    api_lab.run(scenario)
    assert counts(api_lab) == (20, 20)
    assert api_lab.observer.execute(
        "SELECT created_count FROM links.creation_quotas"
    ).fetchone() == (20,)
    assert api_lab.observer.execute("SELECT count(DISTINCT code) FROM links.links").fetchone() == (
        20,
    )
