"""Actual PostgreSQL grants, event deduplication, SQS wire calls and owner stats."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid7

import psycopg
import pytest

from url_shortener.contracts.events import ResolutionEvent, encode
from url_shortener.migrate import apply_migrations
from url_shortener.redirector.publisher import EventPublisher
from url_shortener.storage.permissions import validate_runtime_role_sync
from url_shortener.worker.consumer import Consumer
from url_shortener.worker.settings import WorkerSettings
from url_shortener.worker.store import RejectedEvent, cleanup_batch, record_event

pytestmark = pytest.mark.integration


def worker_settings(base, service, queue=None, **changes):
    return WorkerSettings(
        _env_file=None,
        _secrets_dir=(),
        pg_port=base.pg_port,
        pg_db=base.pg_db,
        pg_user=service.worker_user,
        pg_password=service.passwords["worker"],
        queue_endpoint=queue["endpoint"] if queue else None,
        queue_url=queue["url"] if queue else None,
        worker_long_poll=0,
        **changes,
    )


def test_worker_atomic_dedup_conflicting_payload_and_retention(app_db, postgres_service):
    observer, base = app_db
    apply_migrations(observer)
    settings = worker_settings(base, postgres_service)
    event = ResolutionEvent(uuid7(), uuid7(), datetime.now(UTC))
    with postgres_service.connect(user="worker", database=base.pg_db) as connection:
        validate_runtime_role_sync(connection, service="worker")
        assert record_event(connection, event, settings)
        assert not record_event(connection, event, settings)
        with pytest.raises(RejectedEvent, match="event_id_conflict"):
            record_event(connection, replace(event, link_id=uuid7()), settings)
        for occurred in (
            datetime.now(UTC) - timedelta(days=31),
            datetime.now(UTC) + timedelta(minutes=2),
        ):
            with pytest.raises(RejectedEvent, match="event_time_rejected"):
                record_event(
                    connection, replace(event, event_id=uuid7(), occurred_at=occurred), settings
                )
        assert connection.execute("SELECT count(*) FROM analytics.click_events").fetchone() == (1,)
        assert connection.execute("SELECT count FROM analytics.daily_link_clicks").fetchone() == (
            1,
        )
        for statement in (
            "SELECT * FROM identity.users",
            "SELECT * FROM links.links",
            "SELECT * FROM links.resolvable",
            "CREATE TABLE analytics.nope(id int)",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                connection.execute(statement)
        assert cleanup_batch(connection, settings) == {"click_events": 0, "daily_link_clicks": 0}
    with postgres_service.connect(user="management", database=base.pg_db) as connection:
        assert connection.execute("SELECT count FROM analytics.daily_link_clicks").fetchone() == (
            1,
        )
        for statement in (
            "SELECT * FROM analytics.click_events",
            "DELETE FROM analytics.daily_link_clicks",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                connection.execute(statement)


def test_real_publisher_queue_consumer_and_duplicate_message(
    app_db, postgres_service, event_queue, tmp_path
):
    observer, base = app_db
    apply_migrations(observer)
    settings = worker_settings(
        base, postgres_service, event_queue, metrics_path=tmp_path / "worker.json"
    )
    link_id = uuid7()
    publisher = EventPublisher(event_queue["client"], event_queue["url"], flush_seconds=0.01)
    for _ in range(5):
        assert publisher.offer(link_id)
    asyncio.run(publisher.aclose())
    assert publisher.snapshot()["published"] == 5
    worker = Consumer(settings)
    worker.run(once=True)
    assert observer.execute("SELECT count FROM analytics.daily_link_clicks").fetchone() == (5,)
    event_id, occurred = observer.execute(
        "SELECT event_id, occurred_at FROM analytics.click_events LIMIT 1"
    ).fetchone()
    event_queue["client"].send_message(
        QueueUrl=event_queue["url"],
        MessageBody=encode(ResolutionEvent(event_id, link_id, occurred)),
    )
    duplicate_worker = Consumer(settings)
    duplicate_worker.run(once=True)
    assert duplicate_worker.metrics["duplicates"] == 1
    assert observer.execute("SELECT count FROM analytics.daily_link_clicks").fetchone() == (5,)


def test_owner_stats_are_zero_filled_and_do_not_leak_ownership(api_lab):
    async def scenario(apps, client):
        result = await client.post(
            "/api/v1/links",
            json={"url": "https://example.com/docs"},
            headers={"Idempotency-Key": str(uuid7())},
        )
        assert result.status_code == 201
        link = result.json()
        today = datetime.now(UTC).date()
        api_lab.observer.execute(
            "INSERT INTO analytics.daily_link_clicks VALUES (%s, %s, 4, %s)",
            (UUID(link["id"]), today, datetime.now(UTC)),
        )
        path = f"/api/v1/links/{link['id']}/stats"
        stats = await client.get(path)
        assert stats.status_code == 200
        body = stats.json()
        assert len(body["daily"]) == 7 and sum(day["count"] for day in body["daily"]) == 4
        assert body["updated_through"] is not None and body["may_be_incomplete"] is True
        assert stats.headers["cache-control"] == "no-store"
        assert (
            await client.get(path, headers={"X-Local-Fixture-User": "other"})
        ).status_code == 404
        assert (await client.get(path + "?from=2020-01-01")).status_code == 400
        await api_lab.idle(apps)

    api_lab.run(scenario)


def test_real_gets_publish_but_head_and_errors_do_not(api_lab, event_queue):
    import httpx

    async def scenario(apps, client):
        created = await client.post(
            "/api/v1/links",
            json={"url": "https://example.com/docs"},
            headers={"Idempotency-Key": str(uuid7())},
        )
        link = created.json()
        publisher = EventPublisher(event_queue["client"], event_queue["url"], flush_seconds=0.01)
        apps.redirect.state.publisher = publisher
        short = api_lab.settings.short_origin + "/" + link["code"]
        try:
            assert (await client.send(httpx.Request("GET", short))).status_code == 302
            reads = apps.redirect.state.metrics["source_reads"]
            assert (await client.send(httpx.Request("GET", short))).status_code == 302
            assert apps.redirect.state.metrics["source_reads"] == reads
            assert (await client.send(httpx.Request("HEAD", short))).status_code == 302
            assert (
                await client.send(httpx.Request("GET", api_lab.settings.short_origin + "/zzzzzzzz"))
            ).status_code == 404
            assert (
                await client.send(httpx.Request("GET", api_lab.settings.short_origin + "/livez"))
            ).status_code == 200
        finally:
            await publisher.aclose()
        assert publisher.snapshot()["published"] == 2
        bodies = event_queue["client"].receive_message(
            QueueUrl=event_queue["url"], MaxNumberOfMessages=10
        )["Messages"]
        from url_shortener.contracts.events import decode

        assert len(bodies) == 2
        assert all(decode(m["Body"]).link_id == UUID(link["id"]) for m in bodies)

    api_lab.run(scenario)


def test_cleanup_boundary_replay_never_recounts(app_db, postgres_service):
    observer, base = app_db
    apply_migrations(observer)
    settings = worker_settings(base, postgres_service)
    old = ResolutionEvent(uuid7(), uuid7(), datetime.now(UTC) - timedelta(days=31))
    observer.execute(
        "INSERT INTO analytics.click_events(event_id,link_id,occurred_at) VALUES(%s,%s,%s)",
        (old.event_id, old.link_id, old.occurred_at),
    )
    with postgres_service.connect(user="worker", database=base.pg_db) as connection:
        assert cleanup_batch(connection, settings)["click_events"] == 1
        assert cleanup_batch(connection, settings)["click_events"] == 0
        with pytest.raises(RejectedEvent, match="event_time_rejected"):
            record_event(connection, old, settings)
    assert observer.execute("SELECT count(*) FROM analytics.daily_link_clicks").fetchone() == (0,)


def test_cleanup_cannot_remove_dedup_row_from_an_already_accepted_duplicate(
    app_db, postgres_service
):
    """Cleanup crossing acceptance midnight must not make a duplicate count twice."""
    import threading
    import time

    observer, base = app_db
    apply_migrations(observer)
    settings = worker_settings(base, postgres_service)
    with (
        postgres_service.connect(user="worker", database=base.pg_db) as ingest,
        postgres_service.connect(user="worker", database=base.pg_db) as cleanup,
    ):
        occurred = ingest.execute(
            "SELECT clock_timestamp() - interval '30 days' + interval '2 seconds'"
        ).fetchone()[0]
        event = ResolutionEvent(uuid7(), uuid7(), occurred)
        assert record_event(ingest, event, settings)
        execute = ingest.execute
        accepted, release = threading.Event(), threading.Event()
        outcome = {}

        def pause_after_acceptance(query, *args, **kwargs):
            cursor = execute(query, *args, **kwargs)
            if str(query).startswith("SELECT %s::timestamptz >= now()"):
                accepted.set()
                assert release.wait(5)
            return cursor

        ingest.execute = pause_after_acceptance

        def duplicate():
            try:
                outcome["inserted"] = record_event(ingest, event, settings)
            except Exception as error:
                outcome["error"] = type(error).__name__

        thread = threading.Thread(target=duplicate)
        thread.start()
        try:
            assert accepted.wait(2)
            time.sleep(2.1)
            removed = cleanup_batch(cleanup, settings)
        finally:
            release.set()
            thread.join(timeout=3)
        assert not thread.is_alive()
        assert removed["click_events"] == 0
        assert outcome == {"inserted": False}
        assert cleanup.execute(
            "SELECT count FROM analytics.daily_link_clicks WHERE link_id=%s", (event.link_id,)
        ).fetchone() == (1,)
