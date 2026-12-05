"""Production operator jobs receive only database settings, not application secrets."""

import pytest
from pydantic import ValidationError

from url_shortener.owner_settings import OwnerSettings


def test_production_doctor_uses_auth_without_config_permission(monkeypatch):
    from tests.unit.test_production_settings import production
    from url_shortener import doctor

    class Client:
        def __init__(self, **kwargs):
            assert kwargs["username"] == "management"
            assert kwargs["password"] == "synthetic-cache-password-000000000000"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def ping(self):
            return True

        def config_get(self, *args):
            pytest.fail("Runtime Redis accounts must not inspect server configuration")

    monkeypatch.setattr(doctor.redis, "Redis", Client)
    assert "authenticated scoped account" in doctor._check_redis(
        production("management"), "redis-cache"
    )


def test_owner_does_not_read_application_configuration(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("URLSHORT_MANAGEMENT_GITHUB_CLIENT_SECRET", "unrelated-secret")
    value = OwnerSettings(_secrets_dir=(), pg_password="synthetic-owner", pg_host="postgres")
    assert value.pg_port == 5432
    assert not hasattr(value, "github_client_secret")
    with pytest.raises(ValidationError):
        OwnerSettings(_secrets_dir=(), pg_password="synthetic-owner", pg_host="localhost")


@pytest.mark.parametrize("service", ["management", "redirect"])
def test_server_uses_one_worker_and_preserves_runtime_limits(monkeypatch, service):
    from tests.unit.test_production_settings import production
    from url_shortener import serve

    settings = production(service)
    monkeypatch.setattr(serve, "ManagementSettings", lambda: settings)
    monkeypatch.setattr(serve, "RedirectSettings", lambda: settings)
    calls = []
    monkeypatch.setattr(serve.uvicorn, "run", lambda *args, **kwargs: calls.append(kwargs))
    assert serve.main([service]) == 0
    assert calls[0] | {} == dict(
        factory=True,
        workers=1,
        host="0.0.0.0",
        port=8101 if service == "management" else 8201,
        proxy_headers=False,
        access_log=False,
        limit_concurrency=settings.uvicorn_concurrency,
        timeout_graceful_shutdown=settings.uvicorn_graceful_seconds,
        log_level="warning",
    )
