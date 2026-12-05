"""Authentication cannot be enabled with ambiguous modes or insecure origins."""

import pytest
from pydantic import ValidationError

from url_shortener.config import ManagementSettings, Settings


def config(**changes):
    values = {
        "pg_password": "synthetic-database-secret",
        "app_origin": "https://app.localhost:8000",
        "short_origin": "https://s.localhost:8000",
        "github_client_id": "synthetic-client",
        "github_client_secret": "synthetic-oauth-secret",
        "github_allowed_ids": [101, 202],
        "github_admin_ids": [101],
    }
    return Settings(_env_file=None, _secrets_dir=(), **{**values, **changes})


def test_oauth_config_is_secure_redacted_and_cannot_override_provider():
    settings = config()
    assert settings.github_allowed_ids == frozenset({101, 202})
    assert settings.github_admin_ids == frozenset({101})
    assert settings.github_callback_url == (
        "https://app.localhost:8000/api/v1/auth/github/callback"
    )
    assert "synthetic-oauth-secret" not in repr(settings)
    with pytest.raises(ValidationError):
        config(github_token_url="https://attacker.invalid/token")


@pytest.mark.parametrize(
    "changes",
    [
        {"github_client_secret": None},
        {"github_client_id": None},
        {"github_allowed_ids": []},
        {"github_admin_ids": [303]},
        {"github_allowed_ids": [True]},
        {"github_allowed_ids": [0]},
        {"github_allowed_ids": [2**63]},
        {"app_origin": "http://app.localhost:8000", "short_origin": "http://s.localhost:8000"},
        {"short_origin": "http://s.localhost:8000"},
        {"short_origin": "https://app.localhost:9000"},
        {"local_fixture_auth": True, "local_fixture_key": "synthetic-fixture-key-32-characters"},
        {"sign_in_rate_per_minute": 0},
    ],
)
def test_invalid_auth_configuration_fails_closed(changes):
    with pytest.raises(ValidationError):
        config(**changes)


@pytest.mark.parametrize(
    ("app_origin", "short_origin"),
    [
        ("https://app.localhost:443", "https://s.localhost:443"),
        ("http://app.localhost:80", "http://s.localhost:80"),
        ("https://[0:0:0:0:0:0:0:1]:443", "https://s.localhost:443"),
    ],
)
def test_accepted_origins_route_standard_client_host_headers(app_origin, short_origin):
    import asyncio

    import httpx

    from url_shortener.api.app import create_management_app

    async def scenario():
        settings = ManagementSettings(
            ip_hash_key="synthetic-private-test-ip-key-000000000000",
            _env_file=None,
            _secrets_dir=(),
            pg_password="synthetic",
            app_origin=app_origin,
            short_origin=short_origin,
        )
        app = create_management_app(settings)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=settings.app_origin
        ) as client:
            response = await client.get("/api/v1/session")
        assert response.status_code == 200
        assert response.json() == {"user": None, "csrf_token": None}

    asyncio.run(scenario())
