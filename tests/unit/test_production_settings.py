"""Production is an explicit, strict profile; local access stays loopback-only."""

import pytest
from pydantic import ValidationError

from url_shortener.config import ManagementSettings
from url_shortener.redirector.settings import RedirectSettings
from url_shortener.worker.settings import WorkerSettings


def production(service, **changes):
    values = dict(
        _env_file=None,
        _secrets_dir=(),
        environment="production",
        pg_host="postgres",
        pg_port=5432,
        pg_user=f"urlshort_{service}_app",
        pg_password="synthetic-database-password-000000000000",
    )
    if service != "worker":
        values.update(
            ip_hash_key="synthetic-private-ip-key-000000000000",
            trusted_proxy_cidrs=("10.89.1.2/32",),
            redis_cache_host="redis-cache",
            redis_cache_port=6379,
            redis_limits_host="redis-limits",
            redis_limits_port=6379,
            redis_cache_username=service,
            redis_cache_password="synthetic-cache-password-000000000000",
            redis_limits_username=service,
            redis_limits_password="synthetic-limits-password-000000000000",
            short_origin="https://s.url-ly.in",
        )
    if service == "management":
        values.update(
            app_origin="https://app.url-ly.in:443",
            github_client_id="synthetic-client",
            github_client_secret="synthetic-client-secret",
            github_allowed_ids=[101],
        )
    else:
        values.update(
            queue_region="ap-south-1",
            queue_url="https://sqs.ap-south-1.amazonaws.com/000000000001/events",
        )
    cls = {
        "management": ManagementSettings,
        "redirect": RedirectSettings,
        "worker": WorkerSettings,
    }[service]
    return cls(**(values | changes))


@pytest.mark.parametrize("service", ["management", "redirect", "worker"])
def test_accepts_explicit_production_profile(service):
    assert production(service).environment == "production"


@pytest.mark.parametrize(
    "changes",
    [
        {"short_origin": "http://s.url-ly.in"},
        {"short_origin": "https://127.0.0.1"},
        {"short_origin": "https://s.localhost"},
        {"short_origin": "https://s.url-ly.in:8443"},
        {"short_origin": "https://user:password@s.url-ly.in"},
        {"short_origin": "https://s.url-ly.in/path"},
        {"pg_host": "127.0.0.1"},
        {"pg_host": "remote.example.com"},
        {"pg_port": 15432},
        {"pg_user": "urlshort_redirect_dev"},
        {"trusted_proxy_cidrs": ("10.89.1.0/24",)},
        {"trusted_proxy_cidrs": ("127.0.0.1/32",)},
        {"trusted_proxy_cidrs": ("0.0.0.0/32",)},
        {"trusted_proxy_cidrs": ("192.0.2.1/32",)},
        {"trusted_proxy_cidrs": ("10.89.1.2/32", "10.89.1.3/32")},
        {"redis_cache_host": "localhost"},
        {"redis_limits_port": 16380},
        {"queue_endpoint": "http://127.0.0.1:19324"},
        {"queue_url": None},
        {"queue_region": "us-east-1"},
        {"queue_access_key": "local-fake-access"},
    ],
)
def test_redirect_rejects_unsafe_production_configuration(changes):
    with pytest.raises(ValidationError):
        production("redirect", **changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"github_client_id": None, "github_client_secret": None},
        {"local_fixture_auth": True},
        {"local_fixture_key": "x" * 32},
    ],
)
def test_management_requires_real_sign_in(changes):
    with pytest.raises(ValidationError):
        production("management", **changes)


def test_worker_requires_retention_check():
    with pytest.raises(ValidationError):
        production("worker", queue_retention_check="emulator_unsupported")


def test_local_profile_does_not_accept_container_hosts_or_public_origins():
    for changes in ({"pg_host": "postgres"}, {"short_origin": "https://s.url-ly.in"}):
        with pytest.raises(ValidationError):
            RedirectSettings(
                _env_file=None,
                _secrets_dir=(),
                pg_password="synthetic",
                ip_hash_key="x" * 32,
                **changes,
            )
