"""Real concurrency and receipt behavior in disposable PostgreSQL databases."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest

from url_shortener.dev_owner import ensure_local_owner
from url_shortener.domain.fingerprint import request_fingerprint
from url_shortener.migrate import apply_migrations
from url_shortener.storage.creation_quota import DailyQuotaExceeded, consume_daily_quota
from url_shortener.storage.creation_receipts import (
    COMMIT_ALLOWANCE,
    RECEIPT_RETENTION,
    load_live_receipt,
    lock_creation_key,
    save_receipt,
)

pytestmark = pytest.mark.integration
FIXED_NOW = datetime(2030, 1, 1, 23, 59, 30, tzinfo=UTC)
BODY = {"code": "k7m2q9xa", "expires_at": None, "version": 1}
FINGERPRINT = request_fingerprint({"url": "https://example.com/docs"})


@pytest.fixture
def owner_db(app_db):
    connection, settings = app_db
    apply_migrations(connection)
    owner_id = ensure_local_owner(connection, environment="local")
    return connection, settings, owner_id


async def connect(settings):
    return await psycopg.AsyncConnection.connect(
        host=settings.pg_host,
        port=settings.pg_port,
        dbname=settings.pg_db,
        user=settings.pg_user,
        password=settings.pg_password.get_secret_value(),
        connect_timeout=2,
        autocommit=True,
        options="-c statement_timeout=2000",
    )


def run(settings, work):
    async def scenario():
        async with await connect(settings) as connection:
            return await asyncio.wait_for(work(connection), timeout=5)

    return asyncio.run(scenario())


def test_quota_counts_per_utc_day_and_refuses_at_limit(owner_db):
    observer, settings, owner = owner_db

    async def work(connection):
        for expected in (1, 2):
            async with connection.transaction():
                assert (
                    await consume_daily_quota(connection, owner_id=owner, now=FIXED_NOW, limit=2)
                    == expected
                )
        with pytest.raises(DailyQuotaExceeded) as error:
            async with connection.transaction():
                await consume_daily_quota(connection, owner_id=owner, now=FIXED_NOW, limit=2)
        assert error.value.retry_after == 30
        async with connection.transaction():
            assert (
                await consume_daily_quota(
                    connection, owner_id=owner, now=FIXED_NOW + timedelta(seconds=30), limit=2
                )
                == 1
            )

    run(settings, work)
    assert observer.execute(
        "SELECT created_count FROM links.creation_quotas ORDER BY utc_day"
    ).fetchall() == [(2,), (1,)]


def test_concurrent_quota_never_exceeds_limit(owner_db):
    observer, settings, owner = owner_db

    async def scenario():
        gate = asyncio.Event()

        async def attempt():
            async with await connect(settings) as connection:
                await gate.wait()
                try:
                    async with connection.transaction():
                        count = await consume_daily_quota(
                            connection, owner_id=owner, now=FIXED_NOW, limit=3
                        )
                        await asyncio.sleep(0.02)
                    return count
                except DailyQuotaExceeded:
                    return None

        tasks = [asyncio.create_task(attempt()) for _ in range(5)]
        gate.set()
        return await asyncio.wait_for(asyncio.gather(*tasks), timeout=5)

    results = asyncio.run(scenario())
    assert sorted(result for result in results if result is not None) == [1, 2, 3]
    assert results.count(None) == 2
    assert observer.execute("SELECT created_count FROM links.creation_quotas").fetchall() == [(3,)]


@pytest.mark.parametrize("status", [201, 422])
def test_receipt_round_trip_and_expiry_boundary(owner_db, status):
    observer, settings, owner = owner_db
    key = uuid4()
    expiry = FIXED_NOW + RECEIPT_RETENTION + COMMIT_ALLOWANCE
    body = BODY if status == 201 else {"status": 422, "code": "validation_failed"}

    async def work(connection):
        async with connection.transaction():
            await lock_creation_key(connection, owner_id=owner, key=key)
            await save_receipt(
                connection,
                owner_id=owner,
                key=key,
                fingerprint=FINGERPRINT,
                status=status,
                body=body,
                now=FIXED_NOW,
            )
        async with connection.transaction():
            await lock_creation_key(connection, owner_id=owner, key=key)
            stored = await load_live_receipt(
                connection, owner_id=owner, key=key, now=expiry - timedelta(microseconds=1)
            )
            assert (stored.fingerprint, stored.status, stored.body, stored.expires_at) == (
                FINGERPRINT,
                status,
                body,
                expiry,
            )
        async with connection.transaction():
            await lock_creation_key(connection, owner_id=owner, key=key)
            assert await load_live_receipt(connection, owner_id=owner, key=key, now=expiry) is None
        assert observer.execute("SELECT count(*) FROM links.creation_requests").fetchone() == (0,)
        async with connection.transaction():
            await lock_creation_key(connection, owner_id=owner, key=key)
            await save_receipt(
                connection,
                owner_id=owner,
                key=key,
                fingerprint=FINGERPRINT,
                status=status,
                body=body,
                now=expiry,
            )

    run(settings, work)
    assert observer.execute("SELECT count(*) FROM links.creation_requests").fetchone() == (1,)


def test_duplicate_key_waits_for_the_first_transaction(owner_db):
    observer, settings, owner = owner_db
    key = uuid4()

    async def scenario():
        async with await connect(settings) as first, await connect(settings) as second:
            started = asyncio.Event()

            async def duplicate():
                async with second.transaction():
                    started.set()
                    now = await lock_creation_key(second, owner_id=owner, key=key)
                    receipt = await load_live_receipt(second, owner_id=owner, key=key, now=now)
                    return now, receipt

            task = None
            try:
                async with first.transaction():
                    now = await lock_creation_key(first, owner_id=owner, key=key)
                    task = asyncio.create_task(duplicate())
                    await started.wait()
                    blocked = False
                    for _ in range(100):
                        blocked = observer.execute(
                            "SELECT EXISTS (SELECT FROM pg_locks WHERE pid = %s "
                            "AND locktype = 'advisory' AND NOT granted)",
                            (second.info.backend_pid,),
                        ).fetchone()[0]
                        if blocked:
                            break
                        await asyncio.sleep(0.01)
                    assert blocked and not task.done()
                    await save_receipt(
                        first,
                        owner_id=owner,
                        key=key,
                        fingerprint=FINGERPRINT,
                        status=201,
                        body=BODY,
                        now=now,
                    )
                    cursor = await first.execute("SELECT clock_timestamp()")
                    before_commit = (await cursor.fetchone())[0]
                retry_now, receipt = await asyncio.wait_for(task, timeout=2)
                assert retry_now >= before_commit
                assert receipt.fingerprint == FINGERPRINT
                assert receipt.status == 201 and receipt.body == BODY
            finally:
                if task is not None and not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())
    assert observer.execute("SELECT count(*) FROM links.creation_requests").fetchone() == (1,)


def test_lock_wait_is_bounded(owner_db):
    _, settings, owner = owner_db
    key = uuid4()

    async def scenario():
        async with await connect(settings) as first, await connect(settings) as second:
            async with first.transaction():
                await lock_creation_key(first, owner_id=owner, key=key)
                with pytest.raises(psycopg.errors.LockNotAvailable):
                    async with second.transaction():
                        await second.execute("SET LOCAL lock_timeout = '100ms'")
                        await lock_creation_key(second, owner_id=owner, key=key)

    asyncio.run(asyncio.wait_for(scenario(), timeout=5))


@pytest.mark.parametrize("helper", ["quota", "lock", "load", "save"])
def test_helpers_refuse_to_run_outside_a_transaction(owner_db, helper):
    observer, settings, owner = owner_db
    key = uuid4()

    async def work(connection):
        with pytest.raises(RuntimeError, match="open transaction"):
            match helper:
                case "quota":
                    await consume_daily_quota(connection, owner_id=owner, now=FIXED_NOW)
                case "lock":
                    await lock_creation_key(connection, owner_id=owner, key=key)
                case "load":
                    await load_live_receipt(connection, owner_id=owner, key=key, now=FIXED_NOW)
                case "save":
                    await save_receipt(
                        connection,
                        owner_id=owner,
                        key=key,
                        fingerprint=FINGERPRINT,
                        status=201,
                        body=BODY,
                        now=FIXED_NOW,
                    )

    run(settings, work)
    for table in ("creation_quotas", "creation_requests"):
        assert observer.execute(f"SELECT count(*) FROM links.{table}").fetchone() == (0,)
