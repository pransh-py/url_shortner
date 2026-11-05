"""Translate HTTP inputs/results; creation transaction logic lives in creation.py."""

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from url_shortener.api.creation import create_link
from url_shortener.api.fixture_auth import authenticate
from url_shortener.api.json_body import parse_json, read_json_body, read_json_bytes
from url_shortener.api.lifecycle import if_match, metadata_response, mutate_link, resource_id
from url_shortener.api.problems import Problem, not_found, validation_problem
from url_shortener.domain.errors import ValidationFailed
from url_shortener.domain.lifecycle import MissingVersion, parse_patch_body, require_version_header
from url_shortener.storage.links import load_owned_link

router = APIRouter(prefix="/api/v1/links")


@router.post("")
async def post_link(request: Request):
    actor = await authenticate(request)
    raw = await read_json_bytes(request)
    keys = request.headers.getlist("idempotency-key")
    try:
        if len(keys) != 1:
            raise ValueError
        key = UUID(keys[0])
    except ValueError:
        raise Problem(
            400, "invalid_idempotency_key", "Provide one UUID Idempotency-Key header."
        ) from None
    body = parse_json(raw)
    result = await create_link(request, actor, body, key)
    headers = {"Cache-Control": "no-store"}
    if result.replayed:
        headers["Idempotent-Replayed"] = "true"
    if result.status == 201:
        headers["ETag"] = f'"{result.body["version"]}"'
        headers["Location"] = f"/api/v1/links/{result.body['id']}"
    media = "application/problem+json" if result.status == 422 else "application/json"
    return JSONResponse(result.body, status_code=result.status, headers=headers, media_type=media)


@router.get("/{id}")
async def get_link(id: str, request: Request):
    actor = await authenticate(request)
    link_id = resource_id(id)
    async with request.app.state.pool.connection() as connection:
        link = await load_owned_link(connection, link_id, actor.id)
    if link is None:
        raise not_found()
    return metadata_response(request, link)


@router.patch("/{id}")
async def patch_link(id: str, request: Request):
    actor = await authenticate(request)
    try:
        patch = parse_patch_body(await read_json_body(request), now=datetime.now(UTC))
        require_version_header(if_match(request))
    except ValidationFailed as error:
        raise validation_problem(error) from None
    except MissingVersion:
        raise Problem(428, "version_required", "Provide a specific If-Match ETag.") from None
    link = await mutate_link(request, actor, resource_id(id), action="patch", patch=patch)
    return metadata_response(request, link)


@router.delete("/{id}")
async def delete_link(id: str, request: Request):
    actor = await authenticate(request)
    await mutate_link(request, actor, resource_id(id), action="delete")
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
