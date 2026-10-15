"""A bad setting or driver exception must not expose a synthetic secret."""

import psycopg

from url_shortener import doctor
from url_shortener.config import Settings


def test_doctor_redacts_validation_and_connection_errors(monkeypatch, capsys, tmp_path):
    secret = "synthetic-do-not-print-this-value"

    def invalid_settings():
        return Settings(
            _env_file=None,
            _secrets_dir=tmp_path,
            pg_port=secret,
            pg_password=secret,
        )

    monkeypatch.setattr(doctor, "load_settings", invalid_settings)
    assert doctor.main(["--config-only"]) == 1
    output = capsys.readouterr()
    assert "pg_port" in output.out
    assert secret not in output.out + output.err

    settings = Settings(_env_file=None, _secrets_dir=tmp_path, pg_password=secret)

    def broken_connection(**kwargs):
        raise psycopg.OperationalError(f"connection failed with password={secret}")

    monkeypatch.setattr(doctor, "load_settings", lambda: settings)
    monkeypatch.setattr(doctor.psycopg, "connect", broken_connection)
    assert doctor.main(["--probe", "postgres"]) == 1
    output = capsys.readouterr()
    assert "OperationalError" in output.out
    assert secret not in output.out + output.err
