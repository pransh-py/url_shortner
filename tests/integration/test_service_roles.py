"""Real PostgreSQL grants, bootstrap safety and role-bound application connections."""

import asyncio
import subprocess
from collections import Counter

import psycopg
import pytest
from psycopg import sql
from psycopg_pool import PoolTimeout

from url_shortener.config import ManagementSettings
from url_shortener.migrate import apply_migrations
from url_shortener.ops.roles import RoleBootstrapError, bootstrap_roles
from url_shortener.redirector.settings import RedirectSettings
from url_shortener.storage.permissions import (
    MANAGEMENT_TABLES,
    RuntimeRoleError,
    validate_runtime_role,
)
from url_shortener.storage.pool import create_pool

pytestmark = pytest.mark.integration

REDIRECT_DENIALS = (
    "SELECT * FROM links.links",
    "SELECT * FROM identity.users",
    "SELECT * FROM identity.sessions",
    "SELECT * FROM public.schema_migrations",
    "INSERT INTO links.links (code, owner_id, target_url) "
    "VALUES ('zzzzzzzz', gen_random_uuid(), 'https://example.com/docs')",
    "UPDATE links.links SET state='disabled' WHERE false",
    "DELETE FROM links.links WHERE false",
    "INSERT INTO links.resolvable (code, target_url, state, version) "
    "VALUES ('zzzzzzzz', 'https://example.com/docs', 'active', 1)",
    "UPDATE links.resolvable SET state='disabled' WHERE false",
    "DELETE FROM links.resolvable WHERE false",
    "CREATE TABLE links.forbidden (id int)",
    "CREATE TABLE public.forbidden (id int)",
    "CREATE TEMP TABLE forbidden (id int)",
)
MANAGEMENT_DENIALS = (
    "CREATE TABLE links.forbidden (id int)",
    "CREATE TABLE identity.forbidden (id int)",
    "CREATE TABLE public.forbidden (id int)",
    "CREATE TEMP TABLE forbidden (id int)",
    "ALTER TABLE links.links ADD COLUMN forbidden int",
    "DROP TABLE links.links CASCADE",
    "TRUNCATE links.links CASCADE",
    "SELECT * FROM public.schema_migrations",
)


def bootstrap(service, connection, **changes):
    return bootstrap_roles(
        connection,
        management_user=service.management_user,
        redirect_user=service.redirect_user,
        worker_user=service.worker_user,
        **changes,
    )


def test_runtime_grants_deny_operations_even_with_read_only_default_disabled(
    app_db, postgres_service
):
    observer, settings = app_db
    apply_migrations(observer)
    with postgres_service.connect(user="redirect", database=settings.pg_db) as connection:
        assert connection.execute("SHOW default_transaction_read_only").fetchone() == ("on",)
        assert connection.execute("SELECT * FROM links.resolvable").fetchall() == []
        for statement in REDIRECT_DENIALS:
            with pytest.raises(psycopg.Error) as caught:
                connection.execute(statement)
            assert caught.value.sqlstate in {"42501", "25006"}
        connection.execute("SET default_transaction_read_only = off")
        for statement in REDIRECT_DENIALS:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                connection.execute(statement)
    with postgres_service.connect(user="management", database=settings.pg_db) as connection:
        for statement in MANAGEMENT_DENIALS:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                connection.execute(statement)


def test_catalog_has_exact_explicit_table_grants(app_db):
    observer, _ = app_db
    apply_migrations(observer)
    actual = set(
        observer.execute(
            "SELECT grantee, table_schema || '.' || table_name, privilege_type "
            "FROM information_schema.role_table_grants "
            "WHERE grantee IN ('urlshort_management', 'urlshort_redirect') "
            "AND table_schema IN ('identity', 'links')"
        ).fetchall()
    )
    expected = {
        ("urlshort_management", table, permission)
        for table in MANAGEMENT_TABLES
        for permission in ("SELECT", "INSERT", "UPDATE", "DELETE")
    }
    expected.add(("urlshort_redirect", "links.resolvable", "SELECT"))
    assert actual == expected


def test_role_bootstrap_is_idempotent_and_does_not_reset_passwords(postgres_service):
    service = postgres_service
    with service.connect() as connection:
        assert (
            bootstrap(
                service,
                connection,
                management_password="different-management-secret-never-used",
                redirect_password="different-redirect-secret-never-used",
            )
            == []
        )
    for name in ("management", "redirect"):
        with service.connect(user=name) as connection:
            assert connection.execute("SELECT current_user").fetchone() == (
                getattr(service, f"{name}_user"),
            )


def test_bootstrap_refuses_unsafe_existing_role_without_changing_it(postgres_service):
    service = postgres_service
    with service.connect() as connection:
        connection.execute(
            sql.SQL("ALTER ROLE {} CREATEROLE").format(sql.Identifier(service.management_user))
        )
        try:
            with pytest.raises(RoleBootstrapError):
                bootstrap(service, connection)
            assert connection.execute(
                "SELECT rolcreaterole FROM pg_roles WHERE rolname=%s", (service.management_user,)
            ).fetchone() == (True,)
        finally:
            connection.execute(
                sql.SQL("ALTER ROLE {} NOCREATEROLE").format(
                    sql.Identifier(service.management_user)
                )
            )


def test_bootstrap_refuses_an_overcommitted_connection_budget(postgres_service):
    service = postgres_service
    with service.connect() as connection:
        with pytest.raises(RoleBootstrapError, match="budget"):
            bootstrap(service, connection, management_limit=100)
        assert connection.execute(
            "SELECT rolconnlimit FROM pg_roles WHERE rolname=%s", (service.management_user,)
        ).fetchone() == (20,)


def test_connection_role_limit_is_enforced_by_postgres(postgres_service):
    service = postgres_service
    with service.connect() as admin:
        admin.execute(
            sql.SQL("ALTER ROLE {} CONNECTION LIMIT 1").format(
                sql.Identifier(service.redirect_user)
            )
        )
        try:
            with service.connect(user="redirect"):
                with pytest.raises(psycopg.OperationalError) as caught:
                    service.connect(user="redirect")
                # libpq does not expose a SQLSTATE on startup failures. Verify
                # PostgreSQL's actual verbose FATAL log instead of inventing one.
                assert "too many connections for role" in str(caught.value)
                log = subprocess.run(
                    ["docker", "logs", service.container],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                assert any(
                    "53300" in line and service.redirect_user in line
                    for line in (log.stdout + log.stderr).splitlines()
                )
        finally:
            admin.execute(
                sql.SQL("ALTER ROLE {} CONNECTION LIMIT 50").format(
                    sql.Identifier(service.redirect_user)
                )
            )


def test_owner_credentials_are_rejected_before_a_connection_can_be_borrowed(app_db):
    observer, base = app_db
    apply_migrations(observer)

    async def scenario():
        settings = ManagementSettings(
            _env_file=None,
            _secrets_dir=(),
            ip_hash_key="synthetic-private-test-ip-key-000000000000",
            **base.model_dump(),
        )
        metrics = Counter()
        pool = create_pool(settings, service="management", metrics=metrics, max_size=1)
        try:
            await pool.open(wait=False)
            with pytest.raises(PoolTimeout):
                async with pool.connection():
                    raise AssertionError("Owner connection escaped the configure guard")
            deadline = asyncio.get_running_loop().time() + 1
            while not metrics["runtime_role_rejections"]:
                assert asyncio.get_running_loop().time() < deadline
                await asyncio.sleep(0.01)
            async with await psycopg.AsyncConnection.connect(
                host=base.pg_host,
                port=base.pg_port,
                dbname=base.pg_db,
                user=base.pg_user,
                password=base.pg_password.get_secret_value(),
                autocommit=True,
            ) as connection:
                with pytest.raises(RuntimeRoleError):
                    await validate_runtime_role(connection, service="management")
        finally:
            await pool.close()

    asyncio.run(scenario())


def test_apps_have_separate_resources_and_own_database_readiness(api_lab):
    async def scenario(apps, client):
        assert not hasattr(apps.management.state, "resolver")
        assert not hasattr(apps.management.state, "redirect_pool")
        assert not hasattr(apps.redirect.state, "pool")
        assert not hasattr(apps.redirect.state, "github_provider")
        assert not hasattr(apps.redirect.state, "limiter")
        assert apps.management.state.redis_cache is not apps.redirect.state.redis_cache
        assert apps.management.state.metrics is not apps.redirect.state.metrics
        assert (await client.get("/readyz")).status_code == 200
        assert (await client.get(f"{api_lab.settings.short_origin}/readyz")).status_code == 200
        await api_lab.idle(apps)

    api_lab.run(scenario)


def test_rejected_pool_recovers_on_demand_after_reconnect_timeout(app_db, postgres_service):
    observer, base = app_db
    apply_migrations(observer)
    service = postgres_service

    async def scenario():
        settings = ManagementSettings(
            ip_hash_key="synthetic-private-test-ip-key-000000000000",
            _env_file=None,
            _secrets_dir=(),
            **(
                base.model_dump()
                | {
                    "pg_user": service.management_user,
                    "pg_password": service.passwords["management"],
                }
            ),
        )
        metrics = Counter()
        pool = create_pool(settings, service="management", metrics=metrics, max_size=1)
        # Accelerate only this disposable test's public retry setting.
        pool.reconnect_timeout = 0.05
        with service.connect() as admin:
            admin.execute(
                sql.SQL("ALTER ROLE {} CREATEROLE").format(sql.Identifier(service.management_user))
            )
            try:
                await pool.open(wait=False)
                with pytest.raises(PoolTimeout):
                    async with pool.connection():
                        raise AssertionError("Unsafe role entered a runtime pool")
                deadline = asyncio.get_running_loop().time() + 4
                while pool.get_stats()["pool_size"] != 0:
                    assert asyncio.get_running_loop().time() < deadline
                    await asyncio.sleep(0.02)
                assert metrics["runtime_role_rejections"] >= 2
                admin.execute(
                    sql.SQL("ALTER ROLE {} NOCREATEROLE").format(
                        sql.Identifier(service.management_user)
                    )
                )
                # Once retries are exhausted a new borrower starts fresh growth.
                while True:
                    try:
                        async with pool.connection() as connection:
                            row = await (await connection.execute("SELECT current_user")).fetchone()
                            assert row == (service.management_user,)
                        break
                    except PoolTimeout:
                        assert asyncio.get_running_loop().time() < deadline
            finally:
                admin.execute(
                    sql.SQL("ALTER ROLE {} NOCREATEROLE").format(
                        sql.Identifier(service.management_user)
                    )
                )
                await pool.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("service_name", "table", "column", "privilege"),
    [
        ("redirect", "links.links", "owner_id", "SELECT"),
        ("redirect", "identity.users", "id", "SELECT"),
        ("redirect", "links.resolvable", "state", "UPDATE"),
        ("redirect", "public.schema_migrations", "version", "SELECT"),
        ("management", "public.schema_migrations", "version", "SELECT"),
        ("management", "links.links", "id", "REFERENCES"),
    ],
)
def test_column_only_excess_grants_are_rejected(
    app_db, postgres_service, service_name, table, column, privilege
):
    observer, base = app_db
    apply_migrations(observer)
    login = getattr(postgres_service, f"{service_name}_user")
    schema, name = table.split(".")
    observer.execute(
        sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
            sql.Identifier(schema), sql.Identifier(login)
        )
    )
    observer.execute(
        sql.SQL("GRANT {} ({}) ON {}.{} TO {}").format(
            sql.SQL(privilege),
            sql.Identifier(column),
            sql.Identifier(schema),
            sql.Identifier(name),
            sql.Identifier(login),
        )
    )

    async def scenario():
        async with await psycopg.AsyncConnection.connect(
            host=base.pg_host,
            port=base.pg_port,
            dbname=base.pg_db,
            user=login,
            password=postgres_service.passwords[service_name],
            autocommit=True,
        ) as connection:
            await connection.execute("SET default_transaction_read_only=off")
            row = await (
                await connection.execute(
                    "SELECT has_table_privilege(current_user,%s,%s), "
                    "has_any_column_privilege(current_user,%s,%s)",
                    (table, privilege, table, privilege),
                )
            ).fetchone()
            assert row == (False, True)
            if (table, column, privilege) == ("links.resolvable", "state", "UPDATE"):
                await connection.execute("UPDATE links.resolvable SET state=state WHERE false")
            with pytest.raises(RuntimeRoleError):
                await validate_runtime_role(connection, service=service_name)
        if (service_name, table, column) == ("redirect", "links.links", "owner_id"):
            settings = RedirectSettings(
                ip_hash_key="synthetic-private-test-ip-key-000000000000",
                _env_file=None,
                _secrets_dir=(),
                pg_host=base.pg_host,
                pg_port=base.pg_port,
                pg_db=base.pg_db,
                pg_user=login,
                pg_password=postgres_service.passwords[service_name],
            )
            metrics = Counter()
            pool = create_pool(settings, service="redirect", metrics=metrics, max_size=1)
            try:
                await pool.open(wait=False)
                with pytest.raises(PoolTimeout):
                    async with pool.connection():
                        raise AssertionError("Column grant escaped the pool guard")
                assert metrics["runtime_role_rejections"] >= 1
            finally:
                await pool.close()

    try:
        asyncio.run(scenario())
    finally:
        observer.execute(
            sql.SQL("REVOKE {} ({}) ON {}.{} FROM {}").format(
                sql.SQL(privilege),
                sql.Identifier(column),
                sql.Identifier(schema),
                sql.Identifier(name),
                sql.Identifier(login),
            )
        )
        observer.execute(
            sql.SQL("REVOKE USAGE ON SCHEMA {} FROM {}").format(
                sql.Identifier(schema), sql.Identifier(login)
            )
        )


@pytest.mark.parametrize("option", ["SET TRUE", "INHERIT FALSE"])
def test_unsafe_membership_options_are_rejected_without_rewriting(app_db, postgres_service, option):
    observer, base = app_db
    apply_migrations(observer)
    service = postgres_service
    # INHERIT FALSE removes inherited CONNECT too. Permit this one test to
    # reach the validator instead of stopping at PostgreSQL login refusal.
    observer.execute(
        sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
            sql.Identifier(base.pg_db), sql.Identifier(service.redirect_user)
        )
    )
    with service.connect() as admin:
        admin.execute(
            sql.SQL("GRANT urlshort_redirect TO {} WITH {}").format(
                sql.Identifier(service.redirect_user), sql.SQL(option)
            )
        )
        try:
            query = (
                "SELECT inherit_option,set_option,admin_option FROM pg_auth_members "
                "WHERE member=(SELECT oid FROM pg_roles WHERE rolname=%s)"
            )
            before = admin.execute(query, (service.redirect_user,)).fetchall()
            with pytest.raises(RoleBootstrapError):
                bootstrap(service, admin)
            assert admin.execute(query, (service.redirect_user,)).fetchall() == before

            async def scenario():
                async with await psycopg.AsyncConnection.connect(
                    host=base.pg_host,
                    port=base.pg_port,
                    dbname=base.pg_db,
                    user=service.redirect_user,
                    password=service.passwords["redirect"],
                    autocommit=True,
                ) as connection:
                    with pytest.raises(RuntimeRoleError):
                        await validate_runtime_role(connection, service="redirect")

            asyncio.run(scenario())
        finally:
            admin.execute(
                sql.SQL(
                    "GRANT urlshort_redirect TO {} WITH INHERIT TRUE, SET FALSE, ADMIN FALSE"
                ).format(sql.Identifier(service.redirect_user))
            )
            assert admin.execute(query, (service.redirect_user,)).fetchall() == [
                (True, False, False)
            ]
            observer.execute(
                sql.SQL("REVOKE CONNECT ON DATABASE {} FROM {}").format(
                    sql.Identifier(base.pg_db), sql.Identifier(service.redirect_user)
                )
            )


@pytest.mark.parametrize(
    ("service_name", "column"),
    [
        ("redirect", None),
        ("redirect", "code"),
        ("management", "code"),
    ],
)
def test_grant_options_are_rejected(app_db, postgres_service, service_name, column):
    observer, base = app_db
    apply_migrations(observer)
    login = getattr(postgres_service, f"{service_name}_user")
    table = "links.resolvable" if service_name == "redirect" else "links.links"
    column_sql = sql.SQL("") if column is None else sql.SQL(" ({})").format(sql.Identifier(column))
    observer.execute(
        sql.SQL("GRANT SELECT{} ON {} TO {} WITH GRANT OPTION").format(
            column_sql,
            sql.SQL(table),
            sql.Identifier(login),
        )
    )

    async def scenario():
        async with await psycopg.AsyncConnection.connect(
            host=base.pg_host,
            port=base.pg_port,
            dbname=base.pg_db,
            user=login,
            password=postgres_service.passwords[service_name],
            autocommit=True,
        ) as connection:
            with pytest.raises(RuntimeRoleError):
                await validate_runtime_role(connection, service=service_name)

    try:
        asyncio.run(scenario())
    finally:
        observer.execute(
            sql.SQL("REVOKE SELECT{} ON {} FROM {}").format(
                column_sql,
                sql.SQL(table),
                sql.Identifier(login),
            )
        )


def test_management_accepts_additive_row_grants_on_new_application_tables(app_db, postgres_service):
    observer, base = app_db
    apply_migrations(observer)
    observer.execute("CREATE TABLE links.future_table (id int)")
    observer.execute(
        sql.SQL("GRANT SELECT,INSERT,UPDATE,DELETE ON links.future_table TO {}").format(
            sql.Identifier(postgres_service.management_user)
        )
    )

    async def scenario():
        async with await psycopg.AsyncConnection.connect(
            host=base.pg_host,
            port=base.pg_port,
            dbname=base.pg_db,
            user=postgres_service.management_user,
            password=postgres_service.passwords["management"],
            autocommit=True,
        ) as connection:
            await validate_runtime_role(connection, service="management")

    asyncio.run(scenario())
