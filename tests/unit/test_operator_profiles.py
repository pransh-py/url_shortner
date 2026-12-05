"""Operator checks and child environments keep runtime configuration separate."""

from url_shortener import doctor
from url_shortener.ops.local import child_environment


def test_doctor_loads_each_runtime_profile_without_operator_settings(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    for service in ("management", "redirect"):
        monkeypatch.setenv(
            f"URLSHORT_{service.upper()}_IP_HASH_KEY", "synthetic-private-test-ip-key-000000000000"
        )
        monkeypatch.setenv(f"URLSHORT_{service.upper()}_PG_PASSWORD", "synthetic-password")
        assert doctor.main(["--service", service, "--config-only"]) == 0
    assert "synthetic-password" not in capsys.readouterr().out


def test_child_environment_drops_other_services_and_operator_variables(monkeypatch):
    for key in (
        "URLSHORT_PG_PASSWORD",
        "URLSHORT_MANAGEMENT_PG_PASSWORD",
        "URLSHORT_REDIRECT_PG_PASSWORD",
    ):
        monkeypatch.setenv(key, "synthetic")
    assert {key for key in child_environment("redirect") if key.startswith("URLSHORT_")} == {
        "URLSHORT_REDIRECT_PG_PASSWORD"
    }
