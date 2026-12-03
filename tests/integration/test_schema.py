"""Exercise real PostgreSQL in disposable databases, never the development database."""

from uuid import uuid4

import psycopg
import pytest

import url_shortener.migrate as migrate

pytestmark = pytest.mark.integration


def test_cli_applies_once_then_reports_up_to_date(app_db, monkeypatch, capsys):
    connection, settings = app_db
    monkeypatch.setattr(migrate, "load_settings", lambda: settings)
    assert migrate.main() == 0
    assert "applied 0001_initial" in capsys.readouterr().out
    assert migrate.main() == 0
    assert "up to date" in capsys.readouterr().out
    assert connection.execute("SELECT count(*) FROM public.schema_migrations").fetchone() == (3,)


def test_schema_enforces_link_contract(app_db, subtests):
    connection, _ = app_db
    migrate.apply_migrations(connection)
    owner = connection.execute(
        "INSERT INTO identity.users (provider, provider_user_id) VALUES ('local', 1) RETURNING id"
    ).fetchone()[0]
    insert = "INSERT INTO links.links (code, owner_id, target_url, state) VALUES (%s, %s, %s, %s)"
    target = "https://example.com/docs"
    connection.execute(insert, ("abc12345", owner, target, "active"))
    cursor = connection.execute("SELECT * FROM links.resolvable")
    assert [column.name for column in cursor.description] == [
        "link_id",
        "code",
        "target_url",
        "state",
        "expires_at",
        "version",
    ]
    assert cursor.fetchone()[1:4] == ("abc12345", target, "active")

    cases = [
        (
            "duplicate code",
            psycopg.errors.UniqueViolation,
            insert,
            ("abc12345", owner, target, "active"),
        ),
        (
            "unknown owner",
            psycopg.errors.ForeignKeyViolation,
            insert,
            ("abc12346", uuid4(), target, "active"),
        ),
        (
            "uppercase code",
            psycopg.errors.CheckViolation,
            insert,
            ("ABC12345", owner, target, "active"),
        ),
        (
            "active without target",
            psycopg.errors.CheckViolation,
            insert,
            ("abc12346", owner, None, "active"),
        ),
        (
            "deleted with target",
            psycopg.errors.CheckViolation,
            insert,
            ("abc12346", owner, target, "deleted"),
        ),
        (
            "long target",
            psycopg.errors.CheckViolation,
            insert,
            ("abc12346", owner, "https://example.com/" + "x" * 2030, "active"),
        ),
        (
            "wrong scheme",
            psycopg.errors.CheckViolation,
            insert,
            ("abc12346", owner, "javascript:alert(1)", "active"),
        ),
        (
            "negative quota",
            psycopg.errors.CheckViolation,
            "INSERT INTO links.creation_quotas VALUES (%s, CURRENT_DATE, -1)",
            (owner,),
        ),
        (
            "wrong receipt status",
            psycopg.errors.CheckViolation,
            "INSERT INTO links.creation_requests "
            "(owner_id, idempotency_key, fingerprint, response_status, response_body, expires_at) "
            "VALUES (%s, %s, %s, 200, '{}', now() + interval '1 day')",
            (owner, uuid4(), "a" * 64),
        ),
    ]
    for label, error, statement, parameters in cases:
        with subtests.test(msg=label), pytest.raises(error), connection.transaction():
            connection.execute(statement, parameters)


def test_failed_migration_leaves_no_partial_schema(app_db):
    connection, _ = app_db
    broken = ("0002_broken", b"CREATE TABLE links.partial (id int); SELECT 1/0;")
    with pytest.raises(psycopg.errors.DivisionByZero):
        migrate.apply_migrations(connection, migrate.load_migrations() + [broken])
    assert connection.execute(
        "SELECT to_regclass('links.links'), to_regclass('public.schema_migrations')"
    ).fetchone() == (None, None)


def test_edited_applied_migration_is_rejected(app_db):
    connection, _ = app_db
    migrate.apply_migrations(connection)
    with pytest.raises(migrate.MigrationError, match="changed after it was applied"):
        migrate.apply_migrations(connection, [("0001_initial", b"-- edited")])
