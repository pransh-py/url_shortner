from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus

from url_shortener.config import load_settings

LOCAL_PROVIDER = "local"
LOCAL_PROVIDER_USER_ID = 1


class DevOwnerError(Exception):
    """A problem whose message is safe to print."""


def ensure_local_owner(connection: psycopg.Connection, *, environment: str) -> UUID:
    """Return the demo owner's ID, creating the row only if it is missing."""
    if environment != "local":
        raise DevOwnerError("The demo owner exists only in the local environment.")
    if not connection.autocommit or connection.info.transaction_status != TransactionStatus.IDLE:
        raise DevOwnerError("Needs an idle autocommit connection.")
    try:
        with connection.transaction():
            connection.execute("SET LOCAL lock_timeout = '2s'")
            connection.execute("SET LOCAL statement_timeout = '5s'")
            connection.execute(
                "INSERT INTO identity.users (provider, provider_user_id) VALUES (%s, %s) "
                "ON CONFLICT (provider, provider_user_id) DO NOTHING",
                (LOCAL_PROVIDER, LOCAL_PROVIDER_USER_ID),
            )
            row = connection.execute(
                "SELECT id, role, status FROM identity.users "
                "WHERE provider = %s AND provider_user_id = %s",
                (LOCAL_PROVIDER, LOCAL_PROVIDER_USER_ID),
            ).fetchone()
            if row is None or (row[1], row[2]) != ("user", "active"):
                raise DevOwnerError(
                    "The local owner exists but is not an active user; it was not changed."
                )
    except psycopg.errors.UndefinedTable:
        raise DevOwnerError("Tables missing: run python -m url_shortener.migrate first.") from None
    return row[0]


def main() -> int:
    try:
        settings = load_settings()
        with psycopg.connect(
            host=settings.pg_host,
            port=settings.pg_port,
            dbname=settings.pg_db,
            user=settings.pg_user,
            password=settings.pg_password.get_secret_value(),
            connect_timeout=2,
            autocommit=True,
        ) as connection:
            owner_id = ensure_local_owner(connection, environment=settings.environment)
        print(f"local demo owner {owner_id} in database {settings.pg_db}")
        return 0
    except DevOwnerError as error:
        print(f"FAIL dev_owner: {error}")
    except Exception as error:
        print(f"FAIL dev_owner: {type(error).__name__}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
