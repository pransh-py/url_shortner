"""Explicit local fixtures for Stages 1/2; this is not production authentication."""

import hashlib
import hmac
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import UUID

from starlette.requests import Request

from url_shortener.api.problems import Problem
from url_shortener.config import Settings
from url_shortener.dev_owner import FIXTURE_IDENTITIES

FIXTURES = {name: values[0] for name, values in FIXTURE_IDENTITIES.items()}


@dataclass(frozen=True)
class Actor:
    id: UUID
    role: str


def fixture_user_id(request: Request, settings: Settings) -> int:
    def deny():
        raise Problem(401, "authentication_required", "Local fixture authentication is required.")

    if (
        settings.environment != "local"
        or not settings.local_fixture_auth
        or settings.local_fixture_key is None
    ):
        deny()
    if request.client is None or request.client.host not in {"127.0.0.1", "::1"}:
        deny()
    if any(
        name.lower() in {"forwarded", "x-real-ip"} or name.lower().startswith("x-forwarded-")
        for name in request.headers
    ):
        deny()
    if request.headers.getlist("host") != [urlsplit(settings.app_origin).netloc]:
        deny()
    keys = request.headers.getlist("x-local-fixture-key")
    names = request.headers.getlist("x-local-fixture-user")
    if len(keys) != 1 or len(names) != 1 or names[0] not in FIXTURES:
        deny()
    given = hashlib.sha256(keys[0].encode()).digest()
    expected = hashlib.sha256(settings.local_fixture_key.get_secret_value().encode()).digest()
    if not hmac.compare_digest(given, expected):
        deny()
    if request.method in {"POST", "PATCH", "DELETE"} and request.headers.getlist("origin") != [
        settings.app_origin
    ]:
        raise Problem(403, "origin_rejected", "The request origin is not allowed.")
    return FIXTURES[names[0]]


async def authenticate(request: Request) -> Actor:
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
    if row is None or (admin and row[0] != "admin"):
        raise Problem(403, "forbidden", "This operation is not allowed.")
