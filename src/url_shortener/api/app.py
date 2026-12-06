import logging
import time
from collections import Counter
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse, Response

from url_shortener.api.admin import router as admin_router
from url_shortener.api.admin_users import router as admin_users_router
from url_shortener.api.auth_routes import router as auth_router
from url_shortener.api.errors import install_error_handlers
from url_shortener.api.health import database_readiness
from url_shortener.api.links import router as links_router
from url_shortener.api.middleware import SurfaceMiddleware
from url_shortener.api.openapi_security import API_DESCRIPTION, install_openapi_security
from url_shortener.api.public_links import router as public_links_router
from url_shortener.api.stats import router as stats_router
from url_shortener.api.web import router as web_router
from url_shortener.config import ManagementSettings
from url_shortener.identity.github import GitHubProvider
from url_shortener.observability import MetricsReporter, configure_logging, render_metrics
from url_shortener.storage.link_cache import LinkCache
from url_shortener.storage.pool import create_pool
from url_shortener.storage.rate_limit import CreationLimiter, IpLimiter
from url_shortener.storage.redis_guard import Breaker, create_redis


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = app.state.settings
    async with AsyncExitStack() as cleanup:
        pool = create_pool(
            settings,
            service="management",
            metrics=app.state.metrics,
            max_size=settings.pool_max_size,
        )
        cleanup.push_async_callback(pool.close, timeout=settings.pool_close_timeout)
        await pool.open(wait=False)
        app.state.pool = pool
        app.state.redis_cache = create_redis(settings, "cache")
        cleanup.push_async_callback(app.state.redis_cache.aclose)
        app.state.redis_limits = create_redis(settings, "limits")
        cleanup.push_async_callback(app.state.redis_limits.aclose)
        app.state.cache_guard = Breaker(app.state.metrics, kind="cache", settings=settings)
        app.state.limits_guard = Breaker(app.state.metrics, kind="limits", settings=settings)
        app.state.limiter = CreationLimiter(
            app.state.redis_limits, app.state.limits_guard, app.state.metrics
        )
        app.state.ip_limiter = IpLimiter(
            app.state.redis_limits, app.state.limits_guard, app.state.metrics, settings
        )
        app.state.cache = LinkCache(app.state.redis_cache, app.state.cache_guard, app.state.metrics)
        reporter = MetricsReporter(app.state)
        cleanup.push_async_callback(reporter.aclose)
        yield


def create_management_app(
    settings: ManagementSettings | None = None, *, github_transport=None
) -> FastAPI:
    if settings is None:
        settings = ManagementSettings()
    if not isinstance(settings, ManagementSettings):
        raise TypeError("Management runtime requires ManagementSettings")
    configure_logging()
    app = FastAPI(
        title="URL shortener management API",
        description=API_DESCRIPTION,
        lifespan=lifespan,
    )

    app.state.started_at = time.time()
    app.state.settings = settings
    app.state.metrics = Counter()
    app.state.request_metrics = Counter()
    app.state.github_provider = (
        GitHubProvider(app.state.settings, transport=github_transport)
        if app.state.settings.github_client_id is not None
        else None
    )
    # HTTPX INFO messages contain URLs. OAuth responses and redirects are never request logs.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    app.add_middleware(SurfaceMiddleware, settings=settings, state=app.state, surface="management")
    install_error_handlers(app)

    app.include_router(auth_router)
    app.include_router(public_links_router)
    app.include_router(links_router)
    app.include_router(stats_router)
    app.include_router(admin_router)
    app.include_router(admin_users_router)
    app.include_router(web_router)

    @app.get("/metrics", include_in_schema=False)
    async def metrics() -> Response:
        return Response(render_metrics(app.state), media_type="text/plain; version=0.0.4")

    @app.get("/livez", tags=["operations"])
    async def livez() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", tags=["operations"])
    async def readyz() -> JSONResponse:
        return await database_readiness(
            app.state.pool,
            service="management",
            metrics=app.state.metrics,
            deadline=settings.readiness_deadline,
        )

    install_openapi_security(app)
    return app
