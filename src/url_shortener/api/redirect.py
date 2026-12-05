"""The short host returns redirects; it never fetches a destination itself."""

from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import Response

from url_shortener.api.problems import Problem
from url_shortener.storage.rate_limit import RateLimitExceeded
from url_shortener.storage.redis_guard import RedisUnavailable

router = APIRouter()


@router.api_route("/{code}", methods=["GET", "HEAD"])
async def redirect_link(code: str, request: Request):
    limiter = getattr(request.app.state, "ip_limiter", None)
    if limiter is not None:
        try:
            await limiter.consume_request(
                request,
                datetime.now(UTC),
                request.app.state.settings.redirect_rate_per_minute,
                scope="ip-redirect",
            )
        except RateLimitExceeded as error:
            raise Problem(
                429,
                "redirect_rate_exceeded",
                "Too many redirect requests.",
                retry_after=error.retry_after,
            ) from None
        except RedisUnavailable:
            request.app.state.metrics["redirect_limit_fail_open"] += 1
    link = await request.app.state.resolver.resolve(code)
    publisher = getattr(request.app.state, "publisher", None)
    if request.method == "GET" and publisher is not None:
        publisher.offer(link.link_id)
    return Response(
        status_code=302,
        headers={
            "Location": link.target_url,
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
        },
    )
