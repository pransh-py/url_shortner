"""Per-owner UTC-day creation quota, incremented inside the caller's transaction."""

import math
from datetime import UTC, datetime, time, timedelta
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus

DAILY_CREATION_LIMIT = 1000


class DailyQuotaExceeded(Exception):
    """The daily allowance is used; retry_after is seconds until the next UTC day."""

    def __init__(self, retry_after: int) -> None:
        super().__init__("daily creation quota reached")
        self.retry_after = retry_after


def _require_transaction(connection: psycopg.AsyncConnection) -> None:
    if connection.info.transaction_status != TransactionStatus.INTRANS:
        raise RuntimeError("quota changes must run inside the caller's open transaction")


def seconds_until_next_utc_day(now: datetime) -> int:
    """Whole seconds (rounded up, at least 1) until the next 00:00 UTC."""
    utc_now = now.astimezone(UTC)
    next_day = datetime.combine(utc_now.date() + timedelta(days=1), time(), tzinfo=UTC)
    return max(1, math.ceil((next_day - utc_now).total_seconds()))


CONSUME_QUOTA = """
    INSERT INTO links.creation_quotas AS quota (owner_id, utc_day, created_count)
    VALUES (%s, %s, 1)
    ON CONFLICT (owner_id, utc_day) DO UPDATE
        SET created_count = quota.created_count + 1
        WHERE quota.created_count < %s
    RETURNING created_count
"""


async def consume_daily_quota(
    connection: psycopg.AsyncConnection,
    *,
    owner_id: UUID,
    now: datetime,
    limit: int = DAILY_CREATION_LIMIT,
) -> int:
    """Count one creation for an aware now's UTC day; requires limit >= 1."""
    _require_transaction(connection)
    cursor = await connection.execute(CONSUME_QUOTA, (owner_id, now.astimezone(UTC).date(), limit))
    row = await cursor.fetchone()
    if row is None:
        raise DailyQuotaExceeded(seconds_until_next_utc_day(now))
    return row[0]
