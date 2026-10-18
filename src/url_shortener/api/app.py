import asyncio
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from url_shortener.config import load_settings
from url_shortener.storage.pool import create_pool


@asynccontextmanager
async def lifespan(app: FastAPI):
    pool = create_pool(load_settings())
    await pool.open(wait=False)
    app.state.pool = pool

    try:
        yield
    finally:
        await pool.close()


def create_app() -> FastAPI:
    app = FastAPI(
        title="URL shortener management API",
        lifespan=lifespan,
    )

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

    return app


app = create_app()
