"""The local fixture owner is repeatable and never rewrites existing authority."""

from uuid import UUID

import pytest

import url_shortener.dev_owner as dev_owner
from url_shortener.dev_owner import DevOwnerError, ensure_local_owner
from url_shortener.migrate import apply_migrations

pytestmark = pytest.mark.integration


def test_creates_once_then_reuses_the_same_owner(app_db):
    connection, _ = app_db
    apply_migrations(connection)
    first = ensure_local_owner(connection, environment="local")
    second = ensure_local_owner(connection, environment="local")
    assert isinstance(first, UUID)
    assert first == second
    rows = connection.execute(
        "SELECT id, role, status FROM identity.users "
        "WHERE provider = 'local' AND provider_user_id = 1"
    ).fetchall()
    assert rows == [(first, "user", "active")]
    assert connection.execute("SELECT count(*) FROM identity.users").fetchone() == (1,)


@pytest.mark.parametrize(("role", "status"), [("admin", "active"), ("user", "suspended")])
def test_refuses_admin_or_suspended_owner_without_changing_it(app_db, role, status):
    connection, _ = app_db
    apply_migrations(connection)
    before = connection.execute(
        "INSERT INTO identity.users (provider, provider_user_id, role, status) "
        "VALUES ('local', 1, %s, %s) RETURNING id, role, status, created_at",
        (role, status),
    ).fetchone()
    with pytest.raises(DevOwnerError):
        ensure_local_owner(connection, environment="local")
    after = connection.execute(
        "SELECT id, role, status, created_at FROM identity.users "
        "WHERE provider = 'local' AND provider_user_id = 1"
    ).fetchone()
    assert before == after


def test_non_local_environment_is_refused_before_any_sql():
    with pytest.raises(DevOwnerError, match="local environment"):
        ensure_local_owner(object(), environment="production")


def test_cli_reports_missing_schema_then_creates_owner(app_db, monkeypatch, capsys):
    connection, settings = app_db
    monkeypatch.setattr(dev_owner, "load_settings", lambda: settings)
    assert dev_owner.main() == 1
    missing = capsys.readouterr().out
    assert "run python -m url_shortener.migrate" in missing
    assert "identity.users" not in missing
    assert connection.execute("SELECT to_regclass('identity.users')").fetchone() == (None,)
    apply_migrations(connection)
    assert dev_owner.main() == 0
    success = capsys.readouterr().out
    owner_id = connection.execute(
        "SELECT id FROM identity.users WHERE provider = 'local' AND provider_user_id = 1"
    ).fetchone()[0]
    assert str(owner_id) in success
    if settings.pg_password.get_secret_value() in missing + success:
        pytest.fail("CLI output contained credential material", pytrace=False)


def test_seeds_all_closed_fixtures_once_without_authority_rewrites(app_db):
    connection, _ = app_db
    apply_migrations(connection)
    identities = dev_owner.ensure_local_fixtures(connection, environment="local")
    assert set(identities) == {"owner", "other", "admin"}
    assert dev_owner.ensure_local_fixtures(connection, environment="local") == identities
    assert connection.execute(
        "SELECT provider_user_id, role FROM identity.users ORDER BY provider_user_id"
    ).fetchall() == [(1, "user"), (2, "user"), (3, "admin")]


def test_fixture_seeding_refusal_rolls_back_new_rows(app_db):
    connection, _ = app_db
    apply_migrations(connection)
    connection.execute(
        "INSERT INTO identity.users(provider,provider_user_id,role) VALUES ('local',2,'admin')"
    )
    with pytest.raises(DevOwnerError):
        dev_owner.ensure_local_fixtures(connection, environment="local")
    assert connection.execute("SELECT provider_user_id, role FROM identity.users").fetchall() == [
        (2, "admin")
    ]
