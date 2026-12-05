"""The public process loads only its own configuration and credential sources."""

import os

import pytest
from pydantic import ValidationError

from url_shortener.redirector.settings import RedirectSettings


@pytest.fixture
def isolated_settings(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in os.environ:
        if name.startswith("URLSHORT_REDIRECT_"):
            monkeypatch.delenv(name)
    directory = tmp_path / ".local/secrets/redirect"
    directory.mkdir(parents=True)
    return directory


def test_redirect_uses_its_secret_directory_and_skips_management_files(isolated_settings):
    directory = isolated_settings
    directory.joinpath("URLSHORT_REDIRECT_PG_PASSWORD").write_text("redirect-test-only")
    directory.parent.joinpath("URLSHORT_PG_PASSWORD").write_text("management-test-only")
    directory.parents[2].joinpath(".env").write_text(
        "URLSHORT_PG_PASSWORD=dotenv-test-only\n"
        "URLSHORT_REDIRECT_PG_PORT=25432\n"
        "UNKNOWN_TEST_FIELD=must-not-load\n"
    )

    settings = RedirectSettings(
        ip_hash_key="synthetic-private-test-ip-key-000000000000",
    )

    assert settings.pg_password.get_secret_value() == "redirect-test-only"
    assert settings.pg_port == 15432
    assert "redirect-test-only" not in repr(settings)


def test_redirect_environment_overrides_its_secret_file(isolated_settings, monkeypatch):
    isolated_settings.joinpath("URLSHORT_REDIRECT_PG_PASSWORD").write_text("file-test-only")
    monkeypatch.setenv("URLSHORT_REDIRECT_PG_PASSWORD", "environment-test-only")
    monkeypatch.setenv("URLSHORT_REDIRECT_PG_PORT", "25432")

    settings = RedirectSettings(
        ip_hash_key="synthetic-private-test-ip-key-000000000000",
    )

    assert settings.pg_password.get_secret_value() == "environment-test-only"
    assert settings.pg_port == 25432


def test_management_credentials_cannot_supply_the_redirect_password(isolated_settings, monkeypatch):
    isolated_settings.parent.joinpath("URLSHORT_PG_PASSWORD").write_text("management-test-only")
    monkeypatch.setenv("URLSHORT_PG_PASSWORD", "management-environment-test-only")

    with pytest.raises(ValidationError) as caught:
        RedirectSettings(
            ip_hash_key="synthetic-private-test-ip-key-000000000000",
        )

    errors = caught.value.errors(include_input=False)
    assert any(error["loc"] == ("pg_password",) and error["type"] == "missing" for error in errors)
