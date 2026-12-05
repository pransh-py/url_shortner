"""Management runtime configuration is independent of operator credentials."""

import os

import pytest
from pydantic import ValidationError


@pytest.fixture
def configuration(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in os.environ:
        if name.startswith("URLSHORT_"):
            monkeypatch.delenv(name)
    directory = tmp_path / ".local/secrets/management"
    directory.mkdir(parents=True)
    return directory


def test_management_reads_only_its_own_dotenv_and_secret_files(configuration):
    from url_shortener.config import ManagementSettings

    directory = configuration
    directory.joinpath("URLSHORT_MANAGEMENT_PG_PASSWORD").write_text("runtime-test-only")
    directory.parent.joinpath("URLSHORT_PG_PASSWORD").write_text("owner-test-only")
    directory.parents[2].joinpath(".env").write_text("UNKNOWN_OPERATOR_FIELD=must-not-load\n")
    directory.parents[2].joinpath(".env.management").write_text(
        "URLSHORT_MANAGEMENT_PG_PORT=25432\n"
    )
    settings = ManagementSettings(
        ip_hash_key="synthetic-private-test-ip-key-000000000000",
    )
    assert settings.pg_password.get_secret_value() == "runtime-test-only"
    assert settings.pg_user == "urlshort_management_dev"
    assert settings.pg_port == 25432
    assert "runtime-test-only" not in repr(settings)


def test_operator_password_does_not_satisfy_management_runtime(configuration, monkeypatch):
    from url_shortener.config import ManagementSettings

    monkeypatch.setenv("URLSHORT_PG_PASSWORD", "owner-test-only")
    configuration.parent.joinpath("URLSHORT_PG_PASSWORD").write_text("owner-file-test-only")
    with pytest.raises(ValidationError) as error:
        ManagementSettings(
            ip_hash_key="synthetic-private-test-ip-key-000000000000",
        )
    assert any(item["loc"] == ("pg_password",) for item in error.value.errors(include_input=False))
