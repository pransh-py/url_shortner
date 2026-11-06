"""Opaque secrets and one unambiguous host cookie; never accept authority from JSON."""

import hashlib
import re
import secrets

SESSION_COOKIE = "__Host-session"
OAUTH_COOKIE = "__Host-oauth"
SECRET_SHAPE = re.compile(r"[A-Za-z0-9_-]{43}")


def new_secret() -> str:
    return secrets.token_urlsafe(32)


def digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("ascii")).digest()


def cookie_value(request, name: str) -> str | None:
    values = []
    for header in request.headers.getlist("cookie"):
        for part in header.split(";"):
            key, separator, value = part.strip().partition("=")
            if separator and key == name:
                values.append(value)
    if len(values) != 1 or SECRET_SHAPE.fullmatch(values[0]) is None:
        return None
    return values[0]


def set_cookie(response, name: str, value: str, *, max_age: int) -> None:
    response.set_cookie(
        name, value, max_age=max_age, path="/", secure=True, httponly=True, samesite="lax"
    )


def clear_cookie(response, name: str) -> None:
    response.delete_cookie(name, path="/", secure=True, httponly=True, samesite="lax")
