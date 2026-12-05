"""Administrator block/unblock uses current database authority, never a submitted role."""

from fastapi import APIRouter, Request

from url_shortener.api.auth import authenticate
from url_shortener.api.lifecycle import metadata_response, mutate_link, resource_id
from url_shortener.api.openapi_security import (
    ADMIN_RESPONSES,
    ADMIN_WRITE_DESCRIPTION,
    SESSION_WRITE,
)
from url_shortener.api.problems import Problem

router = APIRouter(prefix="/api/v1/admin/links", tags=["admin"])


async def change_admin_state(id: str, request: Request, action: str):
    actor = await authenticate(request)
    if actor.role != "admin":
        raise Problem(403, "forbidden", "This operation requires an administrator.")
    link = await mutate_link(request, actor, resource_id(id), action=action)
    return metadata_response(request, link)


@router.post(
    "/{id}/block",
    summary="Block a link (administrator)",
    description=ADMIN_WRITE_DESCRIPTION,
    responses=ADMIN_RESPONSES,
    openapi_extra={"security": SESSION_WRITE, "x-required-role": "admin"},
)
async def block_link(id: str, request: Request):
    return await change_admin_state(id, request, "block")


@router.post(
    "/{id}/unblock",
    summary="Unblock a link (administrator)",
    description=ADMIN_WRITE_DESCRIPTION,
    responses=ADMIN_RESPONSES,
    openapi_extra={"security": SESSION_WRITE, "x-required-role": "admin"},
)
async def unblock_link(id: str, request: Request):
    return await change_admin_state(id, request, "unblock")
