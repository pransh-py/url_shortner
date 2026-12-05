"""Each independent HTTP service rejects the other service's host before routing."""

import asyncio
import os
from collections import Counter

import httpx
import pytest
from fastapi import FastAPI, Request

from url_shortener.api.middleware import SurfaceMiddleware
from url_shortener.config import Settings
from url_shortener.redirector.settings import RedirectSettings


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    for name in os.environ:
        if name.startswith("URLSHORT_"):
            monkeypatch.delenv(name)


def make_app(settings, **options):
    app = FastAPI()
    app.state.metrics = Counter()
    app.add_middleware(SurfaceMiddleware, settings=settings, state=app.state, **options)
    calls = []

    @app.get("/livez")
    @app.get("/readyz")
    @app.get("/api/v1/probe")
    @app.get("/k7m2q9xa")
    async def endpoint(request: Request):
        calls.append(request.url.path)
        return {"accepted": True, "active_redirects": app.state.admission["redirect"]}

    return app, calls


@pytest.mark.parametrize("surface", ["redirect", "management"])
def test_service_accepts_its_host_and_rejects_the_other_before_dispatch(surface):
    kind = RedirectSettings if surface == "redirect" else Settings
    settings = kind(
        _env_file=None,
        _secrets_dir=(),
        pg_password="synthetic-test-only",
        **(
            {"ip_hash_key": "synthetic-private-test-ip-key-000000000000"}
            if kind is RedirectSettings
            else {}
        ),
    )
    app, calls = make_app(settings, surface=surface)
    origin = "http://s.localhost:8000" if surface == "redirect" else "http://app.localhost:8000"
    other = "app.localhost:8000" if surface == "redirect" else "s.localhost:8000"
    path = "/k7m2q9xa" if surface == "redirect" else "/api/v1/probe"

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=origin, trust_env=False
        ) as client:
            accepted = await client.get(path)
            rejected = await client.get("/livez", headers={"Host": other})
        assert accepted.status_code == 200
        assert rejected.status_code == 404
        assert calls == [path]

    asyncio.run(scenario())


def test_omitting_surface_preserves_the_existing_combined_mode():
    settings = Settings(_env_file=None, _secrets_dir=(), pg_password="synthetic-test-only")
    app, calls = make_app(settings)

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=settings.app_origin, trust_env=False
        ) as client:
            management = await client.get("/livez")
            redirect = await client.get(f"{settings.short_origin}/livez")
        assert management.status_code == redirect.status_code == 200
        assert calls == ["/livez", "/livez"]

    asyncio.run(scenario())


def test_unknown_surface_fails_before_reading_settings_or_starting_work():
    with pytest.raises(ValueError):
        SurfaceMiddleware(object(), settings=object(), state=object(), surface="redirector")


@pytest.mark.parametrize("surface", [None, "redirect"])
def test_redirect_readiness_is_only_routed_in_explicit_service_mode(surface):
    kind = Settings if surface is None else RedirectSettings
    settings = kind(
        _env_file=None,
        _secrets_dir=(),
        pg_password="synthetic-test-only",
        **(
            {"ip_hash_key": "synthetic-private-test-ip-key-000000000000"}
            if kind is RedirectSettings
            else {}
        ),
    )
    app, calls = make_app(settings, **({} if surface is None else {"surface": surface}))

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=settings.short_origin, trust_env=False
        ) as client:
            result = await client.get("/readyz")
        if surface == "redirect":
            assert result.status_code == 200
            assert result.json()["active_redirects"] == 1
            assert calls == ["/readyz"]
            assert app.state.admission["redirect"] == 0
        else:
            assert result.status_code == 404
            assert calls == []

    asyncio.run(scenario())


def test_redirect_readiness_respects_capacity_while_liveness_remains_available(monkeypatch):
    settings = RedirectSettings(
        ip_hash_key="synthetic-private-test-ip-key-000000000000",
        _env_file=None,
        _secrets_dir=(),
        pg_password="synthetic-test-only",
    )
    app, calls = make_app(settings, surface="redirect")
    app.middleware_stack = app.build_middleware_stack()
    app.state.admission["redirect"] = settings.admission_limit

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=settings.short_origin, trust_env=False
        ) as client:
            ready = await client.get("/readyz")
            live = await client.get("/livez")
        assert ready.status_code == 503
        assert live.status_code == 200
        assert calls == ["/livez"]
        assert app.state.admission["redirect"] == settings.admission_limit
        app.state.admission["redirect"] = 0

    asyncio.run(scenario())
