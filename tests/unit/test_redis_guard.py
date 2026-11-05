"""Circuit state changes and cancellation release, without network timing guesses."""

import asyncio
from collections import Counter

import pytest
from redis.exceptions import ConnectionError

from url_shortener.storage.redis_guard import Breaker, RedisUnavailable


def test_breaker_opens_skips_and_successful_probe_recovers():
    async def scenario():
        now = [0.0]
        guard = Breaker(Counter(), clock=lambda: now[0])
        calls = []

        async def broken():
            calls.append(1)
            raise ConnectionError("synthetic")

        for _ in range(5):
            with pytest.raises(RedisUnavailable):
                await guard.call(broken)
        with pytest.raises(RedisUnavailable):
            await guard.call(broken)
        assert len(calls) == 5
        now[0] = 15.0

        async def good():
            return "ok"

        assert await guard.call(good) == "ok"
        assert guard.failures == 0 and guard.open_until == 0

    asyncio.run(scenario())


def test_half_open_has_one_probe_and_cancellation_releases_it():
    async def scenario():
        now = [20.0]
        guard = Breaker(Counter(), clock=lambda: now[0])
        guard.open_until = 15.0
        entered = asyncio.Event()

        async def slow():
            entered.set()
            await asyncio.Event().wait()

        probe = asyncio.create_task(guard.call(slow))
        await entered.wait()
        with pytest.raises(RedisUnavailable):
            await guard.call(slow)
        probe.cancel()
        with pytest.raises(asyncio.CancelledError):
            await probe
        assert not guard.probing
        now[0] += 15

        async def good():
            return 1

        assert await guard.call(good) == 1

    asyncio.run(scenario())
