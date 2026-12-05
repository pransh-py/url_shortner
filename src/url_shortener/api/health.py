"""Readiness validates the service's own database scope, never Redis."""

import psycopg
from fastapi.responses import JSONResponse

from url_shortener.api.problems import response, unavailable
from url_shortener.storage.db import db_deadline
from url_shortener.storage.permissions import RuntimeRoleError, Service, validate_runtime_role


async def database_readiness(pool, *, service: Service, metrics, deadline: float) -> JSONResponse:
    try:
        async with db_deadline(deadline):
            async with pool.connection() as connection:
                await validate_runtime_role(connection, service=service)
                if service == "redirect":
                    await connection.execute("SELECT 1 FROM links.resolvable LIMIT 0")
    except RuntimeRoleError:
        metrics["runtime_role_rejections"] += 1
        return response(unavailable())
    except psycopg.Error, TimeoutError:
        metrics["readiness_failures"] += 1
        return response(unavailable())
    return JSONResponse({"status": "ready"}, headers={"Cache-Control": "no-store"})
