"""Commit authorized lifecycle changes before best-effort cache invalidation."""

import asyncio
from datetime import UTC, datetime
from uuid import UUID

from fastapi.responses import JSONResponse

from url_shortener.api.auth import recheck_actor
from url_shortener.api.link_metadata import link_metadata
from url_shortener.api.problems import Problem, not_found, validation_problem
from url_shortener.domain.errors import FieldError, ValidationFailed
from url_shortener.domain.lifecycle import (
    MissingVersion,
    Patch,
    StaleVersion,
    TransitionNotAllowed,
    admin_target,
    check_version,
    delete_target,
    owner_target,
)
from url_shortener.observability import audit
from url_shortener.storage.links import apply_lifecycle_change, load_link_for_update


def resource_id(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError:
        raise not_found() from None


def if_match(request) -> str | None:
    values = request.headers.getlist("if-match")
    return ",".join(values) if values else None


def metadata_response(request, link):
    return JSONResponse(
        link_metadata(
            link, short_origin=request.app.state.settings.short_origin, now=datetime.now(UTC)
        ),
        headers={"ETag": f'"{link.version}"', "Cache-Control": "no-store"},
    )


async def invalidate(request, code: str) -> None:
    """Never turn an already-committed mutation into an error for a disposable cache."""
    if request.state.deadline - asyncio.get_running_loop().time() < 0.1:
        request.app.state.metrics["invalidation_skipped"] += 1
        return
    await request.app.state.cache.invalidate(code)


async def mutate_link(request, actor, link_id: UUID, *, action: str, patch: Patch | None = None):
    admin = action in {"block", "unblock"}
    changed = False
    try:
        async with asyncio.timeout_at(request.state.deadline):
            async with request.app.state.pool.connection() as connection:
                async with connection.transaction():
                    await connection.execute("SET LOCAL lock_timeout = '500ms'")
                    await connection.execute("SET LOCAL statement_timeout = '1s'")
                    await recheck_actor(connection, actor, admin=admin)
                    current = await load_link_for_update(
                        connection, link_id, owner_id=None if admin else actor.id
                    )
                    if current is None:
                        raise not_found()
                    if action == "delete" and current.state == "deleted":
                        return current
                    if admin and current.state == "deleted":
                        raise TransitionNotAllowed
                    check_version(if_match(request), current.version)
                    if action == "patch":
                        state = owner_target(current.state, patch)
                        expiry = patch.expires_at if patch.changes_expiry else current.expires_at
                        if patch.changes_expiry and expiry is not None:
                            cursor = await connection.execute("SELECT clock_timestamp()")
                            if expiry <= (await cursor.fetchone())[0]:
                                raise validation_problem(
                                    ValidationFailed(
                                        [FieldError("expires_at", "Must be in the future.")]
                                    )
                                )
                    else:
                        state = (
                            delete_target(current.state)
                            if action == "delete"
                            else admin_target(current.state, action)
                        )
                        expiry = current.expires_at
                    updated = await apply_lifecycle_change(
                        connection, current, state=state, expires_at=expiry
                    )
                    changed = updated.version != current.version
        # Exiting both transaction and mutation timeout precedes expendable cache work.
        if changed:
            audit(actor, action, code=updated.code, version=updated.version)
            await invalidate(request, updated.code)
        return updated
    except MissingVersion:
        raise Problem(428, "version_required", "Provide a specific If-Match ETag.") from None
    except StaleVersion:
        raise Problem(
            412, "version_mismatch", "The link changed; fetch its current ETag."
        ) from None
    except TransitionNotAllowed:
        raise Problem(
            409, "transition_not_allowed", "This lifecycle change is not allowed."
        ) from None
