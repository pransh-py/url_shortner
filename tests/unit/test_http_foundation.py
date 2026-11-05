"""Boundary behavior before domain validation or database mutations."""

import asyncio

import pytest
from pydantic import ValidationError
from starlette.requests import Request

from url_shortener.api.fixture_auth import fixture_user_id
from url_shortener.api.json_body import read_json_body
from url_shortener.api.problems import Problem
from url_shortener.config import Settings

KEY = "synthetic-local-fixture-key-32-characters"


def settings(**changes):
    return Settings(_env_file=None, _secrets_dir=None, pg_password="synthetic", **changes)


def request(body=b"{}", *, method="POST", extra=(), client="127.0.0.1", media="application/json"):
    chunks = iter([(body[:4], len(body) > 4), (body[4:], False)])

    async def receive():
        chunk, more = next(chunks)
        return {
            "type": "http.request",
            "body": chunk,
            "more_body": more,
        }

    headers = [(b"host", b"app.localhost:8000"), (b"content-type", media.encode())]
    headers += [
        (b"x-local-fixture-key", KEY.encode()),
        (b"x-local-fixture-user", b"owner"),
    ]
    headers += [(b"origin", b"http://app.localhost:8000")]
    # Extra headers replace existing ones, matching normal HTTP callers.
    for name, value in extra:
        headers = [(k, v) for k, v in headers if k != name]
        if value is not None:
            headers.append((name, value))
    return Request(
        {
            "type": "http",
            "method": method,
            "path": "/api/v1/links",
            "headers": headers,
            "client": (client, 1),
            "scheme": "http",
        },
        receive,
    )


@pytest.mark.parametrize(
    ("body", "media", "status"),
    [
        (b'{"url":1,"url":2}', "application/json", 400),
        (b'{"x":NaN}', "application/json", 400),
        (b'{"x":Infinity}', "application/json", 400),
        (b'{"x":1e400}', "application/json", 400),
        (b"\xff", "application/json", 400),
        (b"[" * 1500 + b"]" * 1500, "application/json", 400),
        (b" " * 16385, "application/json", 413),
        (b"{}", "text/plain", 415),
    ],
    ids=[
        "duplicate",
        "nan",
        "infinity",
        "overflow-float",
        "utf8",
        "depth",
        "size",
        "media",
    ],
)
def test_strict_body_rejects_unsafe_input(body, media, status):
    with pytest.raises(Problem) as error:
        asyncio.run(read_json_body(request(body, media=media)))
    assert error.value.status == status


def test_body_accepts_json_and_rejects_declared_oversize_before_receiving():
    assert asyncio.run(read_json_body(request(b'{"url":"https://example.com"}'))) == {
        "url": "https://example.com"
    }
    with pytest.raises(Problem) as error:
        asyncio.run(read_json_body(request(extra=[(b"content-length", b"16385")])))
    assert error.value.status == 413


@pytest.mark.parametrize(
    ("changes", "kwargs", "status"),
    [
        ({}, {}, 401),
        (
            {"local_fixture_auth": True, "local_fixture_key": KEY},
            {"client": "203.0.113.5"},
            401,
        ),
        (
            {"local_fixture_auth": True, "local_fixture_key": KEY},
            {"extra": [(b"x-local-fixture-key", b"wrong")]},
            401,
        ),
        (
            {"local_fixture_auth": True, "local_fixture_key": KEY},
            {"extra": [(b"x-forwarded-for", b"127.0.0.1")]},
            401,
        ),
        (
            {"local_fixture_auth": True, "local_fixture_key": KEY},
            {"extra": [(b"host", b"s.localhost:8000")]},
            401,
        ),
        (
            {"local_fixture_auth": True, "local_fixture_key": KEY},
            {"extra": [(b"x-local-fixture-user", b"00000000-0000-0000-0000-000000000001")]},
            401,
        ),
        (
            {"local_fixture_auth": True, "local_fixture_key": KEY},
            {"extra": [(b"x-local-fixture-user", b"unknown")]},
            401,
        ),
        (
            {"local_fixture_auth": True, "local_fixture_key": KEY},
            {"extra": [(b"origin", None)]},
            403,
        ),
        (
            {"local_fixture_auth": True, "local_fixture_key": KEY},
            {"extra": [(b"origin", b"http://other.localhost:8000")]},
            403,
        ),
    ],
)
def test_fixture_gate_fails_closed(changes, kwargs, status):
    with pytest.raises(Problem) as error:
        fixture_user_id(request(**kwargs), settings(**changes))
    assert error.value.status == status


def test_fixture_names_are_closed_and_settings_require_an_explicit_key():
    config = settings(local_fixture_auth=True, local_fixture_key=KEY)
    for name, expected in [("owner", 1), ("other", 2), ("admin", 3)]:
        assert (
            fixture_user_id(request(extra=[(b"x-local-fixture-user", name.encode())]), config)
            == expected
        )
    with pytest.raises(ValidationError):
        settings(local_fixture_auth=True)
    with pytest.raises(ValidationError):
        settings(app_origin="https://example.com")
    with pytest.raises(ValidationError):
        settings(short_origin="http://app.localhost:8000")
