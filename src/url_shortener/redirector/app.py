"""Independent public redirect process: startup and shutdown."""

import time
from collections import Counter
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse, Response

from url_shortener.api.errors import install_error_handlers
from url_shortener.api.health import database_readiness
from url_shortener.api.middleware import SurfaceMiddleware
from url_shortener.api.redirect import router as redirect_router
from url_shortener.contracts.queue import sqs_client
from url_shortener.observability import MetricsReporter, configure_logging, render_metrics
from url_shortener.redirector.publisher import EventPublisher
from url_shortener.redirector.resolver import Resolver
from url_shortener.redirector.settings import RedirectSettings
from url_shortener.storage.link_cache import LinkCache
from url_shortener.storage.pool import create_pool
from url_shortener.storage.rate_limit import IpLimiter
from url_shortener.storage.redis_guard import Breaker, create_redis


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = app.state.settings

    async with AsyncExitStack() as cleanup:
        pool = create_pool(
            settings, service="redirect", metrics=app.state.metrics, max_size=settings.pool_max_size
        )
        cleanup.push_async_callback(pool.close, timeout=settings.pool_close_timeout)
        await pool.open(wait=False)
        app.state.redirect_pool = pool

        client = create_redis(settings, "cache")
        cleanup.push_async_callback(client.aclose)
        app.state.redis_cache = client

        guard = Breaker(app.state.metrics, kind="cache", settings=settings)
        app.state.cache_guard = guard

        cache = LinkCache(client, guard, app.state.metrics)
        app.state.cache = cache

        limits = create_redis(settings, "limits")
        cleanup.push_async_callback(limits.aclose)
        app.state.redis_limits = limits
        limits_guard = Breaker(app.state.metrics, kind="limits", settings=settings)
        app.state.limits_guard = limits_guard
        app.state.ip_limiter = IpLimiter(limits, limits_guard, app.state.metrics, settings)

        resolver = Resolver(pool, settings, app.state.metrics, cache=cache)
        cleanup.push_async_callback(resolver.close)
        app.state.resolver = resolver

        reporter = MetricsReporter(app.state)
        cleanup.push_async_callback(reporter.aclose)
        app.state.publisher = None
        if settings.queue_url:
            publisher = EventPublisher(
                sqs_client(settings),
                settings.queue_url,
                capacity=settings.publisher_capacity,
                batch_size=settings.publisher_batch_size,
                flush_seconds=settings.publisher_flush_seconds,
                connect_timeout=settings.queue_connect_timeout,
                read_timeout=settings.queue_control_timeout,
            )
            app.state.publisher = publisher
            cleanup.push_async_callback(publisher.aclose, budget=settings.publisher_drain_seconds)
        else:
            app.state.metrics["analytics_disabled"] = 1
        yield


def create_redirect_app(settings: RedirectSettings | None = None) -> FastAPI:
    if settings is None:
        settings = RedirectSettings()
    if not isinstance(settings, RedirectSettings):
        raise TypeError("Redirect runtime requires RedirectSettings")
    configure_logging()
    app = FastAPI(title="URL shortener redirect API", lifespan=lifespan)
    app.state.started_at = time.time()
    app.state.settings = settings
    app.state.metrics = Counter()
    app.state.request_metrics = Counter()
    app.add_middleware(SurfaceMiddleware, settings=settings, state=app.state, surface="redirect")
    install_error_handlers(app)

    @app.get("/metrics", include_in_schema=False)
    async def metrics() -> Response:
        return Response(render_metrics(app.state), media_type="text/plain; version=0.0.4")

    @app.get("/livez")
    async def livez() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> JSONResponse:
        return await database_readiness(
            app.state.redirect_pool,
            service="redirect",
            metrics=app.state.metrics,
            deadline=settings.readiness_deadline,
        )

    app.include_router(redirect_router)
    return app
