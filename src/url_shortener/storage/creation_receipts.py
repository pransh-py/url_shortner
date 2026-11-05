"""Saved creation results, inside the caller's transaction and owner/key lock."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.rows import class_row
from psycopg.types.json import Jsonb

RECEIPT_RETENTION = timedelta(hours=24)
# Conditional on the future coordinator enforcing its 3 s mutation deadline:
# this 5 s allowance keeps expiry at least 24 h after commit, up to ~5 s longer.
COMMIT_ALLOWANCE = timedelta(seconds=5)


@dataclass(frozen=True)
class Receipt:
    fingerprint: str
    status: int
    body: dict[str, object]
    expires_at: datetime


def _require_transaction(connection: psycopg.AsyncConnection) -> None:
    if connection.info.transaction_status != TransactionStatus.INTRANS:
        raise RuntimeError("receipt work must run inside the caller's open transaction")


async def lock_creation_key(
    connection: psycopg.AsyncConnection, *, owner_id: UUID, key: UUID
) -> datetime:
    """Acquire the owner/key lock until commit/rollback; caller must bound the wait."""
    _require_transaction(connection)
    await connection.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
        (f"creation:{owner_id}:{key}",),
    )
    cursor = await connection.execute("SELECT clock_timestamp()")
    return (await cursor.fetchone())[0]


async def load_live_receipt(
    connection: psycopg.AsyncConnection, *, owner_id: UUID, key: UUID, now: datetime
) -> Receipt | None:
    """With this key locked, delete an expired receipt, then return any live receipt."""
    _require_transaction(connection)
    await connection.execute(
        "DELETE FROM links.creation_requests "
        "WHERE owner_id = %s AND idempotency_key = %s AND expires_at <= %s",
        (owner_id, key, now),
    )
    async with connection.cursor(row_factory=class_row(Receipt)) as cursor:
        await cursor.execute(
            "SELECT fingerprint, response_status AS status, response_body AS body, expires_at "
            "FROM links.creation_requests WHERE owner_id = %s AND idempotency_key = %s",
            (owner_id, key),
        )
        return await cursor.fetchone()


async def save_receipt(
    connection: psycopg.AsyncConnection,
    *,
    owner_id: UUID,
    key: UUID,
    fingerprint: str,
    status: int,
    body: dict[str, object],
    now: datetime,
) -> None:
    """With this key locked and no live receipt, store the final 201/validation-422."""
    _require_transaction(connection)
    await connection.execute(
        "INSERT INTO links.creation_requests "
        "(owner_id, idempotency_key, fingerprint, response_status, response_body, "
        "created_at, expires_at) VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (
            owner_id,
            key,
            fingerprint,
            status,
            Jsonb(body),
            now,
            now + RECEIPT_RETENTION + COMMIT_ALLOWANCE,
        ),
    )
