"""Independent public redirect process: startup and shutdown."""

from collections import Counter
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from url_shortener.api.errors import install_error_handlers
from url_shortener.api.health import database_readiness
from url_shortener.api.middleware import SurfaceMiddleware
from url_shortener.api.redirect import router as redirect_router
from url_shortener.redirector.resolver import Resolver
from url_shortener.redirector.settings import RedirectSettings
from url_shortener.storage.link_cache import LinkCache
from url_shortener.storage.pool import create_pool
from url_shortener.storage.redis_guard import Breaker, create_redis


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = app.state.settings

    async with AsyncExitStack() as cleanup:
        pool = create_pool(
            settings, service="redirect", metrics=app.state.metrics, max_size=settings.pool_max_size
        )
        cleanup.push_async_callback(pool.close)
        await pool.open(wait=False)
        app.state.redirect_pool = pool

        client = create_redis(settings, "cache")
        cleanup.push_async_callback(client.aclose)
        app.state.redis_cache = client

        guard = Breaker(app.state.metrics, kind="cache")
        app.state.cache_guard = guard

        cache = LinkCache(client, guard, app.state.metrics)
        app.state.cache = cache

        resolver = Resolver(pool, settings, app.state.metrics, cache=cache)
        cleanup.push_async_callback(resolver.close)
        app.state.resolver = resolver

        yield


def create_redirect_app(settings: RedirectSettings | None = None) -> FastAPI:
    if settings is None:
        settings = RedirectSettings()
    if not isinstance(settings, RedirectSettings):
        raise TypeError("Redirect runtime requires RedirectSettings")
    app = FastAPI(title="URL shortener redirect API", lifespan=lifespan)
    app.state.settings = settings
    app.state.metrics = Counter()
    app.add_middleware(SurfaceMiddleware, settings=settings, state=app.state, surface="redirect")
    install_error_handlers(app)

    @app.get("/livez")
    async def livez() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> JSONResponse:
        return await database_readiness(
            app.state.redirect_pool, service="redirect", metrics=app.state.metrics
        )

    app.include_router(redirect_router)
    return app
