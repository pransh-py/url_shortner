"""Separate factories expose only their own HTTP surface and import safely."""

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from url_shortener.config import Settings
from url_shortener.redirector.settings import RedirectSettings


@pytest.fixture(autouse=True)
def clean_runtime_environment(monkeypatch):
    for name in os.environ:
        if name.startswith("URLSHORT_"):
            monkeypatch.delenv(name)


def test_factory_modules_import_without_credentials_or_global_apps(tmp_path):
    environment = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[2]))
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import url_shortener.api.app as m; "
            "import url_shortener.redirector.app as r; "
            "assert not hasattr(m, 'app') and not hasattr(r, 'app')",
        ],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr


def test_redirect_import_does_not_load_management_or_identity_modules(tmp_path):
    environment = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[2]))
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import url_shortener.redirector.app; "
            "assert not [n for n in sys.modules if n == 'url_shortener.api.app' "
            "or n.startswith('url_shortener.api.auth') or n.startswith('url_shortener.identity')]",
        ],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr


def test_factories_are_host_isolated_and_redirects_preserve_get_head_behavior():
    from url_shortener.api.app import create_management_app
    from url_shortener.config import ManagementSettings
    from url_shortener.redirector.app import create_redirect_app

    management_settings = ManagementSettings(
        ip_hash_key="synthetic-private-test-ip-key-000000000000",
        _env_file=None,
        _secrets_dir=(),
        pg_password="synthetic-test-only",
    )
    redirect_settings = RedirectSettings(
        ip_hash_key="synthetic-private-test-ip-key-000000000000",
        _env_file=None,
        _secrets_dir=(),
        pg_password="synthetic-test-only",
    )
    management = create_management_app(management_settings)
    redirect = create_redirect_app(redirect_settings)
    calls = []

    class Resolver:
        async def resolve(self, code):
            calls.append(code)
            return SimpleNamespace(target_url="https://example.com/docs", link_id=uuid4())

    redirect.state.resolver = Resolver()

    async def scenario():
        async with (
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=management),
                base_url=management_settings.app_origin,
                trust_env=False,
            ) as owner,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=redirect),
                base_url=redirect_settings.short_origin,
                trust_env=False,
            ) as visitor,
        ):
            assert (await owner.get("/api/v1/session")).status_code == 200
            assert (await owner.get("/k7m2q9xa")).status_code == 404
            assert (await visitor.get("/api/v1/session")).status_code == 404
            assert (
                await visitor.get("/livez", headers={"Host": "app.localhost:8000"})
            ).status_code == 404
            result = await visitor.get("/k7m2q9xa")
            assert result.status_code == 302
            assert result.headers["location"] == "https://example.com/docs"
            assert result.headers["cache-control"] == "no-store"
            assert (await visitor.head("/k7m2q9xa")).content == b""
        assert calls == ["k7m2q9xa", "k7m2q9xa"]

    asyncio.run(scenario())


def test_factories_reject_settings_for_the_other_role():
    from url_shortener.api.app import create_management_app
    from url_shortener.config import ManagementSettings
    from url_shortener.redirector.app import create_redirect_app

    operator = Settings(_env_file=None, _secrets_dir=(), pg_password="synthetic-test-only")
    manager = ManagementSettings(
        ip_hash_key="synthetic-private-test-ip-key-000000000000",
        _env_file=None,
        _secrets_dir=(),
        pg_password="synthetic-test-only",
    )
    with pytest.raises(TypeError):
        create_management_app(operator)
    with pytest.raises(TypeError):
        create_redirect_app(manager)
