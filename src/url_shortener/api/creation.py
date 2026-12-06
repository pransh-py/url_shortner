"""Coordinate creation: one transaction owns key binding, quota, link and result."""

import asyncio
from dataclasses import dataclass

import psycopg

from url_shortener.api.auth import recheck_actor
from url_shortener.api.link_metadata import link_metadata
from url_shortener.api.problems import Problem, unavailable, validation_problem
from url_shortener.domain.creation import parse_creation_body
from url_shortener.domain.errors import ValidationFailed
from url_shortener.domain.fingerprint import request_fingerprint
from url_shortener.storage.creation_quota import DailyQuotaExceeded, consume_daily_quota
from url_shortener.storage.creation_receipts import (
    load_live_receipt,
    lock_creation_key,
    save_receipt,
)
from url_shortener.storage.links import CodeSpaceExhausted, insert_new_link
from url_shortener.storage.rate_limit import RateLimitExceeded
from url_shortener.storage.redis_guard import RedisUnavailable


@dataclass(frozen=True)
class CreationResult:
    status: int
    body: dict[str, object]
    replayed: bool = False


async def create_link(
    request, actor, body, key, *, rate_limit=None, daily_limit=None
) -> CreationResult:
    settings = request.app.state.settings
    fingerprint = request_fingerprint(body)
    try:
        async with asyncio.timeout_at(request.state.deadline):
            async with request.app.state.pool.connection() as connection:
                async with connection.transaction():
                    await connection.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                    await connection.execute("SET LOCAL lock_timeout = '500ms'")
                    await recheck_actor(connection, actor)
                    remaining = request.state.deadline - asyncio.get_running_loop().time()
                    if remaining <= 0.5:
                        raise unavailable()
                    await connection.execute(
                        "SELECT set_config('lock_timeout', %s, true), "
                        "set_config('statement_timeout', %s, true)",
                        (
                            f"{max(1, int((remaining - 0.5) * 1000))}ms",
                            f"{max(1, int(remaining * 1000))}ms",
                        ),
                    )
                    try:
                        now = await lock_creation_key(connection, owner_id=actor.id, key=key)
                    except psycopg.errors.LockNotAvailable:
                        raise Problem(
                            409,
                            "idempotency_in_progress",
                            "This submission is still in progress.",
                            retry_after=1,
                        ) from None
                    await connection.execute("SET LOCAL lock_timeout = '500ms'")
                    await connection.execute("SET LOCAL statement_timeout = '1s'")
                    receipt = await load_live_receipt(
                        connection, owner_id=actor.id, key=key, now=now
                    )
                    if receipt is not None:
                        if receipt.fingerprint != fingerprint:
                            raise Problem(
                                422,
                                "idempotency_key_reused",
                                "This submission key was used with a different body.",
                            )
                        return CreationResult(receipt.status, receipt.body, True)
                    try:
                        link = parse_creation_body(body, short_host=settings.short_host, now=now)
                    except ValidationFailed as error:
                        result = validation_problem(error).body()
                        await save_receipt(
                            connection,
                            owner_id=actor.id,
                            key=key,
                            fingerprint=fingerprint,
                            status=422,
                            body=result,
                            now=now,
                        )
                        return CreationResult(422, result)
                    await request.app.state.limiter.consume(
                        actor.id,
                        now,
                        settings.creation_rate_per_minute if rate_limit is None else rate_limit,
                    )
                    await consume_daily_quota(
                        connection,
                        owner_id=actor.id,
                        now=now,
                        limit=settings.daily_creation_limit if daily_limit is None else daily_limit,
                    )
                    stored = await insert_new_link(connection, owner_id=actor.id, link=link)
                    cursor = await connection.execute("SELECT clock_timestamp()")
                    fresh_now = (await cursor.fetchone())[0]
                    result = link_metadata(
                        stored, short_origin=settings.short_origin, now=fresh_now
                    )
                    await save_receipt(
                        connection,
                        owner_id=actor.id,
                        key=key,
                        fingerprint=fingerprint,
                        status=201,
                        body=result,
                        now=now,
                    )
                    # Python exits this context (COMMIT) before the return reaches the HTTP handler.
                    return CreationResult(201, result)
    except DailyQuotaExceeded as error:
        raise Problem(
            429,
            "daily_quota_exceeded",
            "The daily creation allowance was reached.",
            retry_after=error.retry_after,
        ) from None
    except RateLimitExceeded as error:
        raise Problem(
            429,
            "creation_rate_exceeded",
            "The creation rate limit was reached.",
            retry_after=error.retry_after,
        ) from None
    except CodeSpaceExhausted, RedisUnavailable:
        raise unavailable() from None
