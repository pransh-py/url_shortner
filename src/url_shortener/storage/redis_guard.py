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
    timeout = getattr(settings, "redis_timeout", REDIS_TIMEOUT)
    username = (
        getattr(settings, "redis_cache_username", None)
        if service == "cache"
        else getattr(settings, "redis_limits_username", None)
    )
    password = (
        getattr(settings, "redis_cache_password", None)
        if service == "cache"
        else getattr(settings, "redis_limits_password", None)
    )
    return redis.Redis(
        host=host,
        port=port,
        username=username.get_secret_value() if username is not None else None,
        password=password.get_secret_value() if password is not None else None,
        # Scoped accounts intentionally have no CLIENT or administrative permission.
        lib_name=None,
        lib_version=None,
        socket_connect_timeout=timeout,
        socket_timeout=timeout,
        max_connections=getattr(settings, "redis_max_connections", 50),
        retry=Retry(NoBackoff(), 0),
        protocol=2,
    )


class Breaker:
    def __init__(self, metrics, *, kind="cache", clock=time.monotonic, settings=None):
        self.timeout = getattr(settings, "redis_timeout", REDIS_TIMEOUT)
        self.threshold = getattr(settings, "redis_failure_threshold", FAILURE_THRESHOLD)
        self.open_seconds = getattr(settings, "redis_open_seconds", OPEN_SECONDS)
        self.metrics = metrics
        self.kind = kind
        self.clock = clock
        self.failures = 0
        self.open_until = 0.0
        self.probing = False

    async def call(self, operation):
        if self.probing or (self.open_until and self.clock() < self.open_until):
            self.metrics["breaker_skips"] += 1
            self.metrics[f"{self.kind}_breaker_skips"] += 1
            raise RedisUnavailable
        probe = bool(self.open_until)
        if probe:
            self.probing = True
        try:
            async with asyncio.timeout(self.timeout):
                result = await operation()
        except asyncio.CancelledError:
            if probe:
                self.open_until = self.clock() + self.open_seconds
            raise
        except RedisError, OSError, TimeoutError:
            self.failures += 1
            self.metrics[f"{self.kind}_errors"] += 1
            if probe or self.failures >= self.threshold:
                self.open_until = self.clock() + self.open_seconds
            raise RedisUnavailable from None
        else:
            self.failures = 0
            self.open_until = 0.0
            return result
        finally:
            if probe:
                self.probing = False
