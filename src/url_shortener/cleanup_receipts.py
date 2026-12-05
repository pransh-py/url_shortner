"""Delete one bounded batch of expired receipts; scheduling is later operations work."""

import argparse
import sys

import psycopg
from psycopg.pq import TransactionStatus

from url_shortener.config import load_settings
from url_shortener.owner_settings import OwnerSettings


class CleanupError(Exception):
    pass


def cleanup_batch(connection: psycopg.Connection) -> int:
    if not connection.autocommit or connection.info.transaction_status != TransactionStatus.IDLE:
        raise CleanupError("Receipt cleanup needs an idle autocommit connection.")
    with connection.transaction():
        connection.execute("SET LOCAL statement_timeout = '5s'")
        connection.execute("SET LOCAL lock_timeout = '500ms'")
        cursor = connection.execute(
            "WITH expired AS (SELECT owner_id, idempotency_key FROM links.creation_requests "
            "WHERE expires_at <= now() ORDER BY expires_at LIMIT 1000 FOR UPDATE SKIP LOCKED) "
            "DELETE FROM links.creation_requests AS receipt USING expired "
            "WHERE receipt.owner_id=expired.owner_id "
            "AND receipt.idempotency_key=expired.idempotency_key"
        )
        return cursor.rowcount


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
            count = cleanup_batch(connection)
        print(f"deleted {count} expired creation receipts")
        return 0
    except CleanupError as error:
        print(f"FAIL cleanup: {error}")
    except Exception as error:
        print(f"FAIL cleanup: {type(error).__name__}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
