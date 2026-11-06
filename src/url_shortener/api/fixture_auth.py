"""Explicit local fixtures for Stages 1/2; this is not production authentication."""

import hashlib
import hmac
from urllib.parse import urlsplit

from starlette.requests import Request

from url_shortener.api.problems import Problem
from url_shortener.config import Settings
from url_shortener.dev_owner import FIXTURE_IDENTITIES

FIXTURES = {name: values[0] for name, values in FIXTURE_IDENTITIES.items()}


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
