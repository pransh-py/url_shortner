"""Redirect resource cleanup covers pending lookups and partial startup failures."""

import asyncio
from collections import Counter
from types import SimpleNamespace

import pytest
from fastapi import FastAPI

from url_shortener.redirector import app as redirect_app
from url_shortener.redirector.resolver import Flight
from url_shortener.redirector.settings import RedirectSettings


@pytest.fixture
def resources(monkeypatch):
    events = []

    class Pool:
        fail_open = False

        async def open(self, *, wait):
            if self.fail_open:
                raise RuntimeError("synthetic startup failure")

        async def close(self, *, timeout=5):
            events.append("pool closed")

    class Client:
        async def aclose(self):
            events.append("redis closed")

    pool, client = Pool(), Client()
    pool.get_stats = lambda: {}
    monkeypatch.setattr(redirect_app, "create_pool", lambda *args, **kwargs: pool)
    monkeypatch.setattr(redirect_app, "create_redis", lambda *args, **kwargs: client)
    app = FastAPI()
    app.state.settings = RedirectSettings(
        ip_hash_key="synthetic-private-test-ip-key-000000000000",
        _env_file=None,
        _secrets_dir=(),
        pg_password="synthetic-test-only",
    )
    app.state.metrics = Counter()
    return SimpleNamespace(app=app, pool=pool, client=client, events=events)


def test_shutdown_cancels_pending_lookup_before_closing_connections(resources):
    async def scenario():
        started = asyncio.Event()

        async def lookup():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                resources.events.append("lookup released")

        async with redirect_app.lifespan(resources.app):
            assert resources.app.state.redirect_pool is resources.pool
            task = asyncio.create_task(lookup())
            await started.wait()
            resolver = resources.app.state.resolver
            resolver.flights["k7m2q9xa"] = Flight(task)

        assert task.cancelled()
        assert resolver.flights == {}
        assert resources.events == [
            "lookup released",
            "redis closed",
            "redis closed",
            "pool closed",
        ]

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["pool", "resolver"])
def test_partial_startup_failure_releases_acquired_resources(resources, monkeypatch, failure):
    if failure == "pool":
        resources.pool.fail_open = True
    else:

        def broken_resolver(*args, **kwargs):
            raise RuntimeError("synthetic startup failure")

        monkeypatch.setattr(redirect_app, "Resolver", broken_resolver)

    async def scenario():
        with pytest.raises(RuntimeError, match="synthetic startup failure"):
            async with redirect_app.lifespan(resources.app):
                raise AssertionError("Startup must fail before serving requests")

    asyncio.run(scenario())
    expected = (
        ["pool closed"] if failure == "pool" else ["redis closed", "redis closed", "pool closed"]
    )
    assert resources.events == expected


def test_production_queue_url_enables_the_publisher_without_an_emulator(resources, monkeypatch):
    from botocore.utils import InstanceMetadataFetcher

    from tests.unit.test_production_settings import production

    def no_fetch(*args, **kwargs):
        pytest.fail("Starting redirect must not fetch metadata credentials")

    monkeypatch.setattr(InstanceMetadataFetcher, "retrieve_iam_role_credentials", no_fetch)
    resources.app.state.settings = production("redirect")

    async def scenario():
        async with redirect_app.lifespan(resources.app):
            assert resources.app.state.publisher is not None
            assert resources.app.state.metrics["analytics_disabled"] == 0

    asyncio.run(scenario())
