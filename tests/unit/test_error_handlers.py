"""Shared handlers keep errors consistent and avoid echoing framework input."""

import asyncio

import httpx
import pytest
from fastapi import FastAPI

from url_shortener.api.problems import Problem


def make_app():
    from url_shortener.api.errors import install_error_handlers

    app = FastAPI()
    install_error_handlers(app)

    @app.get("/expired")
    async def expired():
        raise Problem(410, "link_gone", "This link is disabled or expired.")

    @app.get("/numbers/{number}")
    async def number(number: int):
        return {"number": number}

    return app


@pytest.mark.parametrize(
    ("method", "path", "status", "code"),
    [
        ("GET", "/expired", 410, "link_gone"),
        ("GET", "/missing", 404, "not_found"),
        ("POST", "/numbers/1", 405, "method_not_allowed"),
        ("GET", "/numbers/synthetic-untrusted-input", 422, "validation_failed"),
    ],
)
def test_application_and_framework_failures_use_the_shared_safe_contract(
    method, path, status, code
):
    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=make_app()),
            base_url="http://app.localhost",
            trust_env=False,
        ) as client:
            result = await client.request(method, path)
        assert result.status_code == status
        assert result.json()["code"] == code
        assert result.headers["content-type"].startswith("application/problem+json")
        assert result.headers["cache-control"] == "no-store"
        assert "synthetic-untrusted-input" not in result.text
        if status == 405:
            assert "GET" in result.headers["allow"]

    asyncio.run(scenario())
