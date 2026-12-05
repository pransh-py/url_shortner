"""Bootstrap dedicated runtime logins; never reset an existing password."""

import argparse
import ipaddress
import re
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.pq import TransactionStatus


class RoleBootstrapError(Exception):
    """Unsafe or incomplete role configuration; the transaction is rolled back."""


def _role(connection, name):
    return connection.execute(
        "SELECT oid, rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, "
        "rolreplication, rolbypassrls FROM pg_roles WHERE rolname = %s",
        (name,),
    ).fetchone()


def _validate_existing(connection, name, *, login, group, expected_login):
    row = _role(connection, name)
    if row is None:
        return False
    oid, can_login, *dangerous = row
    if can_login != login or any(dangerous):
        raise RoleBootstrapError("Existing service role has unsafe attributes")
    owns = connection.execute(
        "SELECT EXISTS(SELECT 1 FROM pg_shdepend WHERE refclassid = 'pg_authid'::regclass "
        "AND refobjid = %s AND deptype = 'o') "
        "OR EXISTS(SELECT 1 FROM pg_database WHERE datdba = %s)",
        (oid, oid),
    ).fetchone()[0]
    if owns:
        raise RoleBootstrapError("A service role must not own database objects")
    memberships = connection.execute(
        "SELECT parent.rolname, m.admin_option, m.inherit_option, m.set_option "
        "FROM pg_auth_members m "
        "JOIN pg_roles parent ON parent.oid = m.roleid WHERE m.member = %s",
        (oid,),
    ).fetchall()
    if any(
        not login or parent != group or admin or not inherit or can_set
        for parent, admin, inherit, can_set in memberships
    ):
        raise RoleBootstrapError("Unexpected service role membership")
    if not login:
        members = connection.execute(
            "SELECT member.rolname, m.admin_option FROM pg_auth_members m "
            "JOIN pg_roles member ON member.oid = m.member WHERE m.roleid = %s",
            (oid,),
        ).fetchall()
        if any(member != expected_login or admin for member, admin in members):
            raise RoleBootstrapError("Unexpected member of a service group")
    settings = connection.execute(
        "SELECT setdatabase, unnest(setconfig) FROM pg_db_role_setting WHERE setrole = %s", (oid,)
    ).fetchall()
    if any(
        database != 0
        or group != "urlshort_redirect"
        or not login
        or value.split("=", 1)[0] != "default_transaction_read_only"
        for database, value in settings
    ):
        raise RoleBootstrapError("Unexpected service role session configuration")
    return True


def bootstrap_roles(
    connection,
    *,
    management_user="urlshort_management_dev",
    redirect_user="urlshort_redirect_dev",
    worker_user="urlshort_worker_dev",
    management_password=None,
    redirect_password=None,
    worker_password=None,
    management_limit=20,
    redirect_limit=50,
    worker_limit=5,
    migration_reserve=2,
    operator_reserve=5,
) -> list[str]:
    if (
        not connection.autocommit
        or connection.info.transaction_status != TransactionStatus.IDLE
        or connection.info.dbname != "postgres"
    ):
        raise RoleBootstrapError("Use an idle autocommit connection to the postgres database")
    entries = (
        ("urlshort_management", management_user, management_password, management_limit),
        ("urlshort_redirect", redirect_user, redirect_password, redirect_limit),
        ("urlshort_worker", worker_user, worker_password, worker_limit),
    )
    if any(
        not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", user) or not user.startswith(group + "_")
        for group, user, _, _ in entries
    ):
        raise RoleBootstrapError("Use dedicated service login names")
    if any(
        type(limit) is not int or limit < 1
        for limit in (
            management_limit,
            redirect_limit,
            worker_limit,
            migration_reserve,
            operator_reserve,
        )
    ):
        raise RoleBootstrapError("Connection limits and reserves must be positive integers")
    created = []
    with connection.transaction():
        if not connection.execute(
            "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"
        ).fetchone()[0]:
            raise RoleBootstrapError("Role bootstrap requires a superuser")
        # Password literals must never appear in statement or failed-statement logs.
        connection.execute("SET LOCAL log_statement = 'none'")
        connection.execute("SET LOCAL log_min_error_statement = 'panic'")
        connection.execute("SET LOCAL lock_timeout = '2s'")
        connection.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended('url_shortener.roles', 0))"
        )
        maximum, reserved, super_reserved = connection.execute(
            "SELECT current_setting('max_connections')::int, "
            "current_setting('reserved_connections')::int, "
            "current_setting('superuser_reserved_connections')::int"
        ).fetchone()
        required = (
            management_limit + redirect_limit + worker_limit + migration_reserve + operator_reserve
        )
        if required > maximum - reserved - super_reserved:
            raise RoleBootstrapError("Runtime connection limits exceed the database budget")
        # Validate every existing role before changing any of them.
        exists = {}
        for group, user, _, _ in entries:
            exists[group] = _validate_existing(
                connection, group, login=False, group=group, expected_login=user
            )
            exists[user] = _validate_existing(
                connection, user, login=True, group=group, expected_login=user
            )
        for group, user, password, limit in entries:
            if not exists[group]:
                connection.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(group)))
                created.append(group)
            if not exists[user]:
                if not isinstance(password, str) or len(password) < 32:
                    raise RoleBootstrapError(
                        "A new service login needs a password of at least 32 characters"
                    )
                connection.execute(
                    sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(user), sql.Literal(password)
                    )
                )
                created.append(user)
            for name in (group, user):
                connection.execute(
                    sql.SQL(
                        "ALTER ROLE {} NOSUPERUSER NOCREATEDB NOCREATEROLE "
                        "NOREPLICATION NOBYPASSRLS INHERIT"
                    ).format(sql.Identifier(name))
                )
            connection.execute(
                sql.SQL("ALTER ROLE {} CONNECTION LIMIT {}").format(
                    sql.Identifier(user), sql.Literal(limit)
                )
            )
            connection.execute(
                sql.SQL("GRANT {} TO {} WITH INHERIT TRUE, SET FALSE, ADMIN FALSE").format(
                    sql.Identifier(group), sql.Identifier(user)
                )
            )
        connection.execute(
            sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(
                sql.Identifier(redirect_user)
            )
        )
    return created


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("local", "production"), default="local")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=15432)
    parser.add_argument("--admin-user", default="postgres")
    parser.add_argument("--admin-password-file", type=Path, default=None)
    for service in ("management", "redirect", "worker"):
        parser.add_argument(f"--{service}-user", default=f"urlshort_{service}_dev")
        parser.add_argument(
            f"--{service}-password-file",
            type=Path,
            default=None,
        )
    parser.add_argument("--management-limit", type=int, default=20)
    parser.add_argument("--redirect-limit", type=int, default=50)
    parser.add_argument("--worker-limit", type=int, default=5)
    arguments = parser.parse_args()
    try:
        if arguments.profile == "production":
            if arguments.host != "postgres" or arguments.port != 5432:
                raise RoleBootstrapError("Production bootstrap requires postgres:5432")
            if arguments.admin_password_file is None or any(
                getattr(arguments, f"{service}_password_file") is None
                or getattr(arguments, f"{service}_user").endswith("_dev")
                for service in ("management", "redirect", "worker")
            ):
                raise RoleBootstrapError("Production requires password paths and service logins")
        else:
            if (
                arguments.host != "localhost"
                and not ipaddress.ip_address(arguments.host).is_loopback
            ):
                raise RoleBootstrapError("Local bootstrap accepts loopback hosts only")
            if arguments.admin_password_file is None:
                arguments.admin_password_file = Path(".local/secrets/pg_superuser_password")
            for service in ("management", "redirect", "worker"):
                if getattr(arguments, f"{service}_password_file") is None:
                    setattr(
                        arguments,
                        f"{service}_password_file",
                        Path(f".local/secrets/{service}/URLSHORT_{service.upper()}_PG_PASSWORD"),
                    )
        passwords = {}
        for service in ("management", "redirect", "worker"):
            path = getattr(arguments, f"{service}_password_file")
            passwords[service] = path.read_text().strip() if path.exists() else None
        with psycopg.connect(
            host=arguments.host,
            port=arguments.port,
            dbname="postgres",
            user=arguments.admin_user,
            password=arguments.admin_password_file.read_text().strip(),
            autocommit=True,
            connect_timeout=2,
            options="-c statement_timeout=5000 -c lock_timeout=2000",
        ) as connection:
            created = bootstrap_roles(
                connection,
                management_user=arguments.management_user,
                redirect_user=arguments.redirect_user,
                worker_user=arguments.worker_user,
                management_password=passwords["management"],
                redirect_password=passwords["redirect"],
                worker_password=passwords["worker"],
                management_limit=arguments.management_limit,
                redirect_limit=arguments.redirect_limit,
                worker_limit=arguments.worker_limit,
            )
        print(f"OK runtime roles; {len(created)} created; existing passwords unchanged")
        return 0
    except RoleBootstrapError as error:
        print(f"FAIL role bootstrap: {error}")
    except Exception as error:
        print(f"FAIL role bootstrap: {type(error).__name__}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
