import logging
from collections import Counter
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from url_shortener.api.admin import router as admin_router
from url_shortener.api.admin_users import router as admin_users_router
from url_shortener.api.auth_routes import router as auth_router
from url_shortener.api.errors import install_error_handlers
from url_shortener.api.health import database_readiness
from url_shortener.api.links import router as links_router
from url_shortener.api.middleware import SurfaceMiddleware
from url_shortener.api.web import router as web_router
from url_shortener.config import ManagementSettings
from url_shortener.identity.github import GitHubProvider
from url_shortener.storage.link_cache import LinkCache
from url_shortener.storage.pool import create_pool
from url_shortener.storage.rate_limit import CreationLimiter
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
        cleanup.push_async_callback(pool.close)
        await pool.open(wait=False)
        app.state.pool = pool
        app.state.redis_cache = create_redis(settings, "cache")
        cleanup.push_async_callback(app.state.redis_cache.aclose)
        app.state.redis_limits = create_redis(settings, "limits")
        cleanup.push_async_callback(app.state.redis_limits.aclose)
        app.state.cache_guard = Breaker(app.state.metrics, kind="cache")
        app.state.limits_guard = Breaker(app.state.metrics, kind="limits")
        app.state.limiter = CreationLimiter(
            app.state.redis_limits, app.state.limits_guard, app.state.metrics
        )
        app.state.cache = LinkCache(app.state.redis_cache, app.state.cache_guard, app.state.metrics)
        yield


def create_management_app(
    settings: ManagementSettings | None = None, *, github_transport=None
) -> FastAPI:
    if settings is None:
        settings = ManagementSettings()
    if not isinstance(settings, ManagementSettings):
        raise TypeError("Management runtime requires ManagementSettings")
    app = FastAPI(
        title="URL shortener management API",
        lifespan=lifespan,
    )

    app.state.settings = settings
    app.state.metrics = Counter()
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
    app.include_router(links_router)
    app.include_router(admin_router)
    app.include_router(admin_users_router)
    app.include_router(web_router)

    @app.get("/livez")
    async def livez() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> JSONResponse:
        return await database_readiness(
            app.state.pool, service="management", metrics=app.state.metrics
        )

    return app
