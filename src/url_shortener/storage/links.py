"""Insert one new link inside the caller's transaction; never commit here."""

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.rows import class_row

from url_shortener.domain.codes import generate_code
from url_shortener.domain.creation import NewLink

MAX_CODE_ATTEMPTS = 5


class CodeSpaceExhausted(Exception):
    """Five generated codes were already taken; the caller rolls back and returns 503."""


@dataclass(frozen=True)
class StoredLink:
    id: UUID
    code: str
    target_url: str | None  # None only for future deleted tombstones
    state: str
    expires_at: datetime | None
    version: int
    created_at: datetime


INSERT_LINK = """
    INSERT INTO links.links (code, owner_id, target_url, expires_at)
    VALUES (%s, %s, %s, %s)
    ON CONFLICT (code) DO NOTHING
    RETURNING id, code, target_url, state, expires_at, version, created_at
"""


async def insert_new_link(
    connection: psycopg.AsyncConnection, *, owner_id: UUID, link: NewLink
) -> StoredLink:
    """Insert `link` for a trusted owner; the caller commits or rolls back."""
    if connection.info.transaction_status != TransactionStatus.INTRANS:
        raise RuntimeError("insert_new_link must run inside the caller's open transaction")
    async with connection.cursor(row_factory=class_row(StoredLink)) as cursor:
        for _ in range(MAX_CODE_ATTEMPTS):
            await cursor.execute(
                INSERT_LINK, (generate_code(), owner_id, link.url, link.expires_at)
            )
            stored = await cursor.fetchone()
            if stored is not None:
                return stored
    raise CodeSpaceExhausted("No free short code after 5 attempts.")
