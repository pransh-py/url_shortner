import asyncio
import logging
from collections import Counter
from contextlib import AsyncExitStack, asynccontextmanager

import psycopg
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from url_shortener.api.admin import router as admin_router
from url_shortener.api.admin_users import router as admin_users_router
from url_shortener.api.auth_routes import router as auth_router
from url_shortener.api.links import router as links_router
from url_shortener.api.middleware import SurfaceMiddleware
from url_shortener.api.problems import Problem, response
from url_shortener.api.redirect import router as redirect_router
from url_shortener.api.web import router as web_router
from url_shortener.config import Settings, load_settings
from url_shortener.identity.github import GitHubProvider
from url_shortener.redirector.resolver import Resolver
from url_shortener.storage.link_cache import LinkCache
from url_shortener.storage.pool import create_pool
from url_shortener.storage.rate_limit import CreationLimiter
from url_shortener.storage.redis_guard import Breaker, create_redis


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = app.state.settings
    async with AsyncExitStack() as cleanup:
        pool = create_pool(settings)
        await pool.open(wait=False)
        cleanup.push_async_callback(pool.close)
        app.state.pool = pool
        redirect_pool = create_pool(settings, redirect=True)
        await redirect_pool.open(wait=False)
        cleanup.push_async_callback(redirect_pool.close)
        app.state.redirect_pool = redirect_pool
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
        app.state.resolver = Resolver(
            redirect_pool, settings, app.state.metrics, cache=app.state.cache
        )
        cleanup.push_async_callback(app.state.resolver.close)
        yield


def create_app(settings: Settings | None = None, *, github_transport=None) -> FastAPI:
    app = FastAPI(
        title="URL shortener management API",
        lifespan=lifespan,
    )

    app.state.settings = load_settings() if settings is None else settings
    app.state.metrics = Counter()
    app.state.github_provider = (
        GitHubProvider(app.state.settings, transport=github_transport)
        if app.state.settings.github_client_id is not None
        else None
    )
    # HTTPX INFO messages contain URLs. OAuth responses and redirects are never request logs.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    app.add_middleware(SurfaceMiddleware, settings=app.state.settings, state=app.state)

    @app.exception_handler(Problem)
    async def problem_handler(request, error):
        return response(error)

    @app.exception_handler(HTTPException)
    async def http_error(request, error):
        codes = {404: "not_found", 405: "method_not_allowed"}
        detail = (
            "The requested resource was not found."
            if error.status_code == 404
            else "The HTTP request could not be handled."
        )
        result = response(
            Problem(error.status_code, codes.get(error.status_code, "http_error"), detail)
        )
        for name, value in (error.headers or {}).items():
            if name.lower() == "allow":
                result.headers["Allow"] = value
        return result

    @app.exception_handler(RequestValidationError)
    async def request_error(request, error):
        return response(Problem(422, "validation_failed", "The request contains invalid fields."))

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
        try:
            async with asyncio.timeout(3):
                async with app.state.pool.connection() as connection:
                    await connection.execute("SELECT 1")
        except psycopg.Error, TimeoutError:
            return JSONResponse(
                {
                    "type": "about:blank",
                    "title": "Service Unavailable",
                    "status": 503,
                    "detail": "The database is not ready.",
                    "code": "dependency_unavailable",
                },
                status_code=503,
                media_type="application/problem+json",
                headers={"Retry-After": "1", "Cache-Control": "no-store"},
            )

        return JSONResponse(
            {"status": "ready"},
            headers={"Cache-Control": "no-store"},
        )

    app.include_router(redirect_router)
    return app


app = create_app()
