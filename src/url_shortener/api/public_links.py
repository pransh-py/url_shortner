"""Public creation without a session; ownership and management APIs remain private."""

import asyncio
from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from url_shortener.api.auth import Actor, require_origin
from url_shortener.api.creation import create_link
from url_shortener.api.json_body import read_json_body
from url_shortener.api.problems import Problem, not_found, unavailable
from url_shortener.observability import audit
from url_shortener.storage.rate_limit import RateLimitExceeded
from url_shortener.storage.redis_guard import RedisUnavailable

router = APIRouter(prefix="/api/v1/public", tags=["public creation"])
PUBLIC_FIELDS = ("code", "short_url", "expires_at", "created_at")


async def anonymous_owner(pool, *, deadline: float) -> Actor:
    async with asyncio.timeout_at(deadline), pool.connection() as connection:
        async with connection.transaction():
            await connection.execute("SET LOCAL lock_timeout = '500ms'")
            await connection.execute("SET LOCAL statement_timeout = '1s'")
            query = (
                "SELECT id, role, status FROM identity.users "
                "WHERE provider = 'anonymous' AND provider_user_id = 1"
            )
            row = await (await connection.execute(query)).fetchone()
            if row is None:
                # The unique provider/id pair converges concurrent first requests.
                # Existing role/status is deliberately never changed by public traffic.
                await connection.execute(
                    "INSERT INTO identity.users (provider, provider_user_id) "
                    "VALUES ('anonymous', 1) ON CONFLICT (provider, provider_user_id) DO NOTHING"
                )
                row = await (await connection.execute(query)).fetchone()
            if row is None or (row[1], row[2]) != ("user", "active"):
                raise unavailable()
    return Actor(row[0], "user")


@router.get("/config", summary="Read public creation availability")
async def public_configuration(request: Request):
    settings = request.app.state.settings
    return {
        "public_creation_enabled": settings.public_creation_enabled,
        "github_sign_in_enabled": settings.github_client_id is not None,
    }


@router.post(
    "/links",
    summary="Create a short link without signing in",
    description=(
        "Public when enabled. Requires the exact configured app Origin, JSON url and optional "
        "expires_at, and one UUIDv4 Idempotency-Key. No cookie or CSRF token is required "
        "or issued. "
        "Retry an unchanged submission with the same random key; it is not a visitor identity. "
        "IP/global attempt limits apply to replays too; only new links consume the shared daily "
        "creation budget. Anonymous links cannot be listed, edited or deleted by visitors."
    ),
    responses={
        201: {"description": "Short link created or replayed; Location is the short URL."},
        403: {"description": "Origin missing or rejected."},
        404: {"description": "Public creation disabled."},
        429: {"description": "IP/global attempt limit or shared daily budget reached."},
        503: {"description": "A required dependency is unavailable."},
    },
)
async def public_creation(request: Request):
    settings = request.app.state.settings
    if not settings.public_creation_enabled:
        raise not_found()
    require_origin(request)
    now = datetime.now(UTC)
    try:
        await request.app.state.ip_limiter.consume_request(
            request, now, settings.public_creation_ip_rate_per_minute, scope="ip-public-create"
        )
        await request.app.state.limiter.consume(
            "global", now, settings.public_creation_rate_per_minute, scope="public-create"
        )
    except RateLimitExceeded as error:
        raise Problem(
            429,
            "creation_rate_exceeded",
            "The creation rate limit was reached.",
            retry_after=error.retry_after,
        ) from None
    except RedisUnavailable:
        raise unavailable() from None
    values = request.headers.getlist("idempotency-key")
    try:
        if len(values) != 1:
            raise ValueError
        key = UUID(values[0])
        if key.version != 4 or len(values[0]) != 36 or str(key) != values[0].lower():
            raise ValueError
    except ValueError:
        raise Problem(
            400, "invalid_idempotency_key", "Provide one random UUIDv4 Idempotency-Key."
        ) from None
    body = await read_json_body(request)
    actor = await anonymous_owner(request.app.state.pool, deadline=request.state.deadline)
    result = await create_link(
        request,
        actor,
        body,
        key,
        rate_limit=settings.public_creation_rate_per_minute,
        daily_limit=settings.public_daily_creation_limit,
    )
    headers = {"Cache-Control": "no-store"}
    if result.replayed:
        headers["Idempotent-Replayed"] = "true"
    if result.status == 201:
        if not result.replayed:
            audit(actor, "create", code=result.body["code"], version=result.body["version"])
        headers["Location"] = result.body["short_url"]
        return JSONResponse(
            {name: result.body[name] for name in PUBLIC_FIELDS}, status_code=201, headers=headers
        )
    return JSONResponse(
        result.body,
        status_code=result.status,
        headers=headers,
        media_type="application/problem+json",
    )
