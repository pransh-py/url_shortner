"""Current administrators can suspend accounts; reinstatement never restores sessions."""

from fastapi import APIRouter, Request
from fastapi.responses import Response

from url_shortener.api.auth import authenticate, recheck_actor
from url_shortener.api.lifecycle import resource_id
from url_shortener.api.openapi_security import (
    ADMIN_RESPONSES,
    ADMIN_WRITE_DESCRIPTION,
    SESSION_WRITE,
)
from url_shortener.api.problems import Problem, not_found
from url_shortener.observability import audit

router = APIRouter(prefix="/api/v1/admin/users", tags=["admin"])


async def change_user(request: Request, id: str, *, suspend: bool):
    actor = await authenticate(request)
    if actor.role != "admin":
        raise Problem(403, "forbidden", "This operation requires an administrator.")
    target_id = resource_id(id)
    async with request.app.state.pool.connection() as connection:
        async with connection.transaction():
            await connection.execute("SET LOCAL lock_timeout = '500ms'")
            await recheck_actor(connection, actor, admin=True)
            if suspend and target_id == actor.id:
                raise Problem(
                    409, "self_suspension_rejected", "An administrator cannot suspend themself."
                )
            cursor = await connection.execute(
                "SELECT id FROM identity.users WHERE id = %s FOR UPDATE", (target_id,)
            )
            if await cursor.fetchone() is None:
                raise not_found()
            await connection.execute(
                "UPDATE identity.users SET status = %s WHERE id = %s",
                ("suspended" if suspend else "active", target_id),
            )
            if suspend:
                # Separate READ COMMITTED statement sees sessions from a racing, committed login.
                await connection.execute(
                    "UPDATE identity.sessions SET revoked_at = clock_timestamp() "
                    "WHERE user_id = %s AND revoked_at IS NULL",
                    (target_id,),
                )
    audit(actor, "suspend" if suspend else "reinstate", user_id=target_id)
    return Response(status_code=204)


@router.post(
    "/{id}/suspend",
    summary="Suspend a user (administrator)",
    description=ADMIN_WRITE_DESCRIPTION,
    responses=ADMIN_RESPONSES,
    openapi_extra={"security": SESSION_WRITE, "x-required-role": "admin"},
)
async def suspend_user(id: str, request: Request):
    return await change_user(request, id, suspend=True)


@router.post(
    "/{id}/reinstate",
    summary="Reinstate a user (administrator)",
    description=ADMIN_WRITE_DESCRIPTION,
    responses=ADMIN_RESPONSES,
    openapi_extra={"security": SESSION_WRITE, "x-required-role": "admin"},
)
async def reinstate_user(id: str, request: Request):
    return await change_user(request, id, suspend=False)
