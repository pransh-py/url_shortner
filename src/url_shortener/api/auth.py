"""Shared authorization seam; fixture access stays an explicit local mode."""

import hmac
from dataclasses import dataclass
from uuid import UUID

from starlette.requests import Request

from url_shortener.api.fixture_auth import fixture_user_id
from url_shortener.api.problems import Problem
from url_shortener.identity.tokens import SECRET_SHAPE, SESSION_COOKIE, cookie_value, digest
from url_shortener.storage.sessions import (
    IDLE_LIFETIME,
    load_session,
    revoke_session,
    touch_session,
)


@dataclass(frozen=True)
class Actor:
    id: UUID
    role: str
    session_id: UUID | None = None


def require_origin(request: Request) -> None:
    if request.headers.getlist("origin") != [request.app.state.settings.app_origin]:
        raise Problem(403, "origin_rejected", "The request origin is not allowed.")


def require_csrf(request: Request, expected: str) -> None:
    values = request.headers.getlist("x-csrf-token")
    if (
        len(values) != 1
        or SECRET_SHAPE.fullmatch(values[0]) is None
        or not hmac.compare_digest(values[0], expected)
    ):
        raise Problem(403, "csrf_rejected", "The session CSRF token is missing or invalid.")


def session_actor(session, settings) -> Actor:
    role = (
        "admin"
        if session.role == "admin" and session.provider_user_id in settings.github_admin_ids
        else "user"
    )
    return Actor(session.user_id, role, session.id)


async def resolve_session(request: Request):
    settings = request.app.state.settings
    token = cookie_value(request, SESSION_COOKIE)
    if token is None or settings.github_client_id is None:
        return None
    async with request.app.state.pool.connection() as connection:
        session = await load_session(connection, digest(token))
        if session is None or session.provider != "github":
            return None
        if session.provider_user_id not in settings.github_allowed_ids:
            async with connection.transaction():
                await connection.execute("SET LOCAL lock_timeout = '500ms'")
                await revoke_session(connection, session.id)
            return None
        if session.status != "active":
            raise Problem(403, "account_suspended", "This account is not active.")
        if not session.live:
            return None
        await touch_session(connection, session.id)
    return session


async def authenticate(request: Request) -> Actor:
    settings = request.app.state.settings
    mutation = request.method not in {"GET", "HEAD", "OPTIONS"}
    if mutation:
        require_origin(request)
    if not settings.local_fixture_auth:
        session = await resolve_session(request)
        if session is None:
            raise Problem(401, "authentication_required", "Sign in to continue.")
        if mutation:
            require_csrf(request, session.csrf_token)
        return session_actor(session, settings)
    fixture = fixture_user_id(request, request.app.state.settings)
    async with request.app.state.pool.connection() as connection:
        cursor = await connection.execute(
            "SELECT id, role, status FROM identity.users "
            "WHERE provider = 'local' AND provider_user_id = %s",
            (fixture,),
        )
        row = await cursor.fetchone()
    if row is None:
        raise Problem(401, "authentication_required", "Local fixture authentication is required.")
    if row[2] != "active":
        raise Problem(403, "account_suspended", "This account is not active.")
    return Actor(row[0], row[1])


async def recheck_actor(connection, actor: Actor, *, admin=False) -> None:
    """Pin current account authority inside a mutation, before taking link/key locks."""
    cursor = await connection.execute(
        "SELECT role, status FROM identity.users WHERE id = %s FOR SHARE", (actor.id,)
    )
    row = await cursor.fetchone()
    if row is not None and row[1] != "active":
        raise Problem(403, "account_suspended", "This account is not active.")
    if row is None or (admin and (row[0] != "admin" or actor.role != "admin")):
        raise Problem(403, "forbidden", "This operation is not allowed.")
    if actor.session_id is not None:
        # User -> session -> link/key is the shared lock order for every mutation.
        cursor = await connection.execute(
            "SELECT revoked_at, absolute_expires_at, last_seen_at, clock_timestamp() "
            "FROM identity.sessions WHERE id = %s AND user_id = %s FOR SHARE",
            (actor.session_id, actor.id),
        )
        session = await cursor.fetchone()
        if (
            session is None
            or session[0] is not None
            or session[1] <= session[3]
            or session[2] + IDLE_LIFETIME <= session[3]
        ):
            raise Problem(401, "authentication_required", "Sign in to continue.")
