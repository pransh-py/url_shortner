"""Bound each Redis operation and pause retries after repeated dependency failures."""

import asyncio
import time

import redis.asyncio as redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry

REDIS_TIMEOUT = 0.05
FAILURE_THRESHOLD = 5
OPEN_SECONDS = 15.0


class RedisUnavailable(Exception):
    pass


def create_redis(settings, service: str):
    host = settings.redis_cache_host if service == "cache" else settings.redis_limits_host
    port = settings.redis_cache_port if service == "cache" else settings.redis_limits_port
    return redis.Redis(
        host=host,
        port=port,
        socket_connect_timeout=REDIS_TIMEOUT,
        socket_timeout=REDIS_TIMEOUT,
        max_connections=50,
        retry=Retry(NoBackoff(), 0),
        protocol=2,
    )


class Breaker:
    def __init__(self, metrics, *, kind="cache", clock=time.monotonic):
        self.metrics = metrics
        self.kind = kind
        self.clock = clock
        self.failures = 0
        self.open_until = 0.0
        self.probing = False

    async def call(self, operation):
        if self.probing or (self.open_until and self.clock() < self.open_until):
            self.metrics["breaker_skips"] += 1
            raise RedisUnavailable
        probe = bool(self.open_until)
        if probe:
            self.probing = True
        try:
            async with asyncio.timeout(REDIS_TIMEOUT):
                result = await operation()
        except asyncio.CancelledError:
            if probe:
                self.open_until = self.clock() + OPEN_SECONDS
            raise
        except RedisError, OSError, TimeoutError:
            self.failures += 1
            self.metrics[f"{self.kind}_errors"] += 1
            if probe or self.failures >= FAILURE_THRESHOLD:
                self.open_until = self.clock() + OPEN_SECONDS
            raise RedisUnavailable from None
        else:
            self.failures = 0
            self.open_until = 0.0
            return result
        finally:
            if probe:
                self.probing = False
