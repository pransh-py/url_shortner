"""Public availability is explicit and production no longer depends on OAuth setup."""

import asyncio
import json
import os
import subprocess
from pathlib import Path

import httpx

from tests.unit.test_production_settings import production
from url_shortener.api.app import create_management_app
from url_shortener.config import ManagementSettings


def test_production_accepts_public_creation_without_github():
    settings = production(
        "management", public_creation_enabled=True, github_client_id=None, github_client_secret=None
    )
    assert settings.public_creation_enabled and settings.github_client_id is None
    assert production("management", public_creation_enabled=True).github_client_id is not None


def test_public_config_contains_only_availability_and_defaults_off():
    async def run():
        app = create_management_app(
            ManagementSettings(
                _env_file=None,
                _secrets_dir=(),
                pg_password="synthetic-unused",
                ip_hash_key="synthetic-private-key-00000000000000",
            )
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://app.localhost:8000"
        ) as client:
            result = await client.get("/api/v1/public/config")
            assert result.status_code == 200
            assert result.json() == {
                "public_creation_enabled": False,
                "github_sign_in_enabled": False,
            }
            assert result.headers["cache-control"] == "no-store"

    asyncio.run(run())


def test_production_compose_validates_without_any_oauth_secret(tmp_path):
    root = Path(__file__).resolve().parents[2]
    env = {k: v for k, v in os.environ.items() if not k.startswith("URLSHORT_")}
    env.update(
        URLSHORT_IMAGE="example.invalid/reviewed-image@sha256:" + "a" * 64,
        URLSHORT_SECRETS_DIR=str(tmp_path / "private"),
        URLSHORT_CADDY_DATA_DIR=str(tmp_path / "data"),
        URLSHORT_CADDY_CONFIG_DIR=str(tmp_path / "config"),
        URLSHORT_ROOT_HOST="url-ly.in",
        URLSHORT_APP_HOST="app.url-ly.in",
        URLSHORT_SHORT_HOST="s.url-ly.in",
        URLSHORT_QUEUE_REGION="ap-south-1",
        URLSHORT_QUEUE_URL="https://sqs.ap-south-1.amazonaws.com/000000000001/events",
        URLSHORT_CADDY_TLS="operator@example.com",
        URLSHORT_ACME_CA="https://acme-staging-v02.api.letsencrypt.org/directory",
    )
    command = [
        "docker",
        "compose",
        "--env-file",
        os.devnull,
        "-f",
        str(root / "compose.production.yaml"),
    ]
    result = subprocess.run(
        [*command, "config", "--format", "json"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    model = json.loads(result.stdout)
    management = model["services"]["management"]
    assert management["environment"]["URLSHORT_MANAGEMENT_PUBLIC_CREATION_ENABLED"] == "true"
    assert not any("GITHUB" in key for key in management["environment"])
    assert "management-oauth" not in model["secrets"]
    assert not any(item["source"] == "management-oauth" for item in management["secrets"])
    # The optional override still requires deliberate GitHub configuration.
    incomplete = subprocess.run(
        [*command, "-f", str(root / "compose.production.github.yaml"), "config", "--quiet"],
        env=env,
        capture_output=True,
    )
    assert incomplete.returncode != 0
