"""Exercise insertion, collision recovery and rollback in disposable PostgreSQL."""

import asyncio
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

import url_shortener.storage.links as storage
from url_shortener.dev_owner import ensure_local_owner
from url_shortener.domain.codes import is_valid_code
from url_shortener.domain.creation import NewLink
from url_shortener.migrate import apply_migrations
from url_shortener.storage.links import CodeSpaceExhausted, insert_new_link

pytestmark = pytest.mark.integration


@pytest.fixture
def owner_db(app_db):
    connection, settings = app_db
    apply_migrations(connection)
    owner_id = ensure_local_owner(connection, environment="local")
    return connection, settings, owner_id


def run(settings, work, *, in_transaction=True):
    async def scenario():
        connection = await psycopg.AsyncConnection.connect(
            host=settings.pg_host,
            port=settings.pg_port,
            dbname=settings.pg_db,
            user=settings.pg_user,
            password=settings.pg_password.get_secret_value(),
            connect_timeout=2,
            autocommit=True,
        )
        async with connection:
            if in_transaction:
                async with connection.transaction():
                    return await work(connection)
            return await work(connection)

    return asyncio.run(scenario())


def test_inserts_with_database_defaults(owner_db):
    connection, settings, owner_id = owner_db
    expires_at = datetime.now(UTC) + timedelta(days=1)
    target = "https://example.com/Docs/A%2Fb?b=2&a=1#Frag"

    async def work(async_connection):
        return await insert_new_link(
            async_connection, owner_id=owner_id, link=NewLink(target, expires_at)
        )

    stored = run(settings, work)
    assert is_valid_code(stored.code)
    assert stored.state == "active"
    assert stored.version == 1
    assert stored.target_url == target
    assert stored.expires_at == expires_at
    assert stored.created_at.utcoffset() is not None
    assert connection.execute(
        "SELECT owner_id, id FROM links.links WHERE code = %s", (stored.code,)
    ).fetchone() == (owner_id, stored.id)


def test_collision_retries_without_overwriting(owner_db, monkeypatch):
    connection, settings, owner_id = owner_db
    original = "https://example.com/original"
    connection.execute(
        "INSERT INTO links.links (code, owner_id, target_url) VALUES ('aaaaaaaa', %s, %s)",
        (owner_id, original),
    )
    codes = iter(["aaaaaaaa", "bbbbbbbb"])
    monkeypatch.setattr(storage, "generate_code", lambda: next(codes))

    async def work(async_connection):
        return await insert_new_link(
            async_connection, owner_id=owner_id, link=NewLink("https://example.com/new")
        )

    stored = run(settings, work)
    assert stored.code == "bbbbbbbb"
    assert connection.execute(
        "SELECT target_url FROM links.links WHERE code = 'aaaaaaaa'"
    ).fetchone() == (original,)
    assert connection.execute("SELECT count(*) FROM links.links").fetchone() == (2,)


def test_exhaustion_rolls_back_the_callers_transaction(owner_db, monkeypatch):
    connection, settings, owner_id = owner_db
    connection.execute(
        "INSERT INTO links.links (code, owner_id, target_url) "
        "VALUES ('aaaaaaaa', %s, 'https://example.com/original')",
        (owner_id,),
    )
    attempts = []

    def colliding_code():
        attempts.append("attempt")
        return "aaaaaaaa"

    monkeypatch.setattr(storage, "generate_code", colliding_code)

    async def work(async_connection):
        await async_connection.execute(
            "INSERT INTO links.creation_quotas (owner_id, utc_day, created_count) "
            "VALUES (%s, CURRENT_DATE, 1)",
            (owner_id,),
        )
        return await insert_new_link(
            async_connection, owner_id=owner_id, link=NewLink("https://example.com/new")
        )

    with pytest.raises(CodeSpaceExhausted):
        run(settings, work)
    assert len(attempts) == 5
    assert connection.execute("SELECT count(*) FROM links.creation_quotas").fetchone() == (0,)
    assert connection.execute("SELECT count(*) FROM links.links").fetchone() == (1,)


def test_requires_an_open_transaction_before_sql(owner_db, monkeypatch):
    connection, settings, owner_id = owner_db

    def unexpected_generation():
        pytest.fail("Code generation happened before the transaction guard")

    monkeypatch.setattr(storage, "generate_code", unexpected_generation)

    async def work(async_connection):
        return await insert_new_link(
            async_connection, owner_id=owner_id, link=NewLink("https://example.com/new")
        )

    with pytest.raises(RuntimeError, match="open transaction"):
        run(settings, work, in_transaction=False)
    assert connection.execute("SELECT count(*) FROM links.links").fetchone() == (0,)
