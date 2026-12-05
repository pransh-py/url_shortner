"""Delete one bounded batch per auth table; run deliberately against the configured DB."""

import argparse

import psycopg
from psycopg.pq import TransactionStatus

from url_shortener.config import load_settings
from url_shortener.owner_settings import OwnerSettings


def cleanup_auth(connection, *, batch_size: int = 1000) -> tuple[int, int]:
    if not 1 <= batch_size <= 1000:
        raise ValueError("Batch size must be between 1 and 1000.")
    if not connection.autocommit or connection.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("Cleanup requires an idle autocommit connection.")
    with connection.transaction():
        connection.execute("SET LOCAL statement_timeout = '2s'")
        connection.execute("SET LOCAL lock_timeout = '500ms'")
        attempts = connection.execute(
            "WITH old AS (SELECT state_hash FROM identity.oauth_attempts "
            "WHERE expires_at <= clock_timestamp() ORDER BY expires_at "
            "LIMIT %s FOR UPDATE SKIP LOCKED) DELETE FROM identity.oauth_attempts a "
            "USING old WHERE a.state_hash = old.state_hash",
            (batch_size,),
        ).rowcount
        sessions = connection.execute(
            "WITH old AS (SELECT id FROM identity.sessions "
            "WHERE revoked_at IS NOT NULL OR absolute_expires_at <= clock_timestamp() "
            "OR last_seen_at <= clock_timestamp() - interval '12 hours' "
            "ORDER BY absolute_expires_at LIMIT %s FOR UPDATE SKIP LOCKED) "
            "DELETE FROM identity.sessions s USING old WHERE s.id = old.id",
            (batch_size,),
        ).rowcount
    return attempts, sessions


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-size", type=int, default=1000)
    parser.add_argument("--profile", choices=("local", "production"), default="local")
    args = parser.parse_args()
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
            attempts, sessions = cleanup_auth(connection, batch_size=args.batch_size)
        print(f"removed OAuth attempts={attempts}, sessions={sessions}")
        return 0
    except Exception as error:
        print(f"FAIL cleanup_auth: {type(error).__name__}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
