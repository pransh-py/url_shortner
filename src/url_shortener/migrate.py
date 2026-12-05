import argparse
import hashlib
import re
import sys
from importlib.resources import files

import psycopg
from psycopg.pq import TransactionStatus

from url_shortener.config import load_settings
from url_shortener.owner_settings import OwnerSettings


class MigrationError(Exception):
    pass


def load_migrations() -> list[tuple[str, bytes]]:
    migrations = []
    directory = files("url_shortener") / "migrations"

    for path in sorted(directory.iterdir(), key=lambda item: item.name):
        if path.is_file() and path.name.endswith(".sql"):
            if not re.fullmatch(r"\d{4}_[a-z0-9_]+\.sql", path.name):
                raise MigrationError("Invalid migration filename")

            migrations.append((path.name.removesuffix(".sql"), path.read_bytes()))

    return migrations


def apply_migrations(connection, migrations=None) -> list[str]:
    if not connection.autocommit or connection.info.transaction_status != TransactionStatus.IDLE:
        raise MigrationError("Migrations require an idle autocommit connection")

    migrations = load_migrations() if migrations is None else migrations
    applied = []

    with connection.transaction():
        connection.execute("SET LOCAL lock_timeout = '5s'")

        connection.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended('url_shortener.migrate', 0))"
        )

        connection.execute(
            "CREATE TABLE IF NOT EXISTS public.schema_migrations ("
            "version text PRIMARY KEY, sha256 text NOT NULL "
            "CHECK (sha256 ~ '^[0-9a-f]{64}$'), "
            "applied_at timestamptz NOT NULL DEFAULT now())"
        )

        for version, contents in migrations:
            checksum = hashlib.sha256(contents).hexdigest()

            recorded = connection.execute(
                "SELECT sha256 FROM public.schema_migrations WHERE version = %s",
                (version,),
            ).fetchone()

            if recorded:
                if recorded[0] != checksum:
                    raise MigrationError(f"{version} changed after it was applied")
                continue

            connection.execute(contents)

            connection.execute(
                "INSERT INTO public.schema_migrations (version, sha256) VALUES (%s, %s)",
                (version, checksum),
            )

            applied.append(version)

    return applied


def main(argv=()) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("local", "production"), default="local")
    args = parser.parse_args(argv)
    try:
        settings = OwnerSettings() if args.profile == "production" else load_settings()

        with psycopg.connect(
            host=settings.pg_host,
            port=settings.pg_port,
            dbname=settings.pg_db,
            user=settings.pg_user,
            password=settings.pg_password.get_secret_value(),
            connect_timeout=2,
            autocommit=True,
        ) as connection:
            applied = apply_migrations(connection)

        if applied:
            print(f"applied {', '.join(applied)} to database {settings.pg_db}")
        else:
            print(f"database {settings.pg_db} is up to date")

        return 0

    except MigrationError as error:
        print(f"FAIL migrate: {error}")

    except Exception as error:
        print(f"FAIL migrate: {type(error).__name__}")

    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
