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


async def load_owned_link(connection, link_id: UUID, owner_id: UUID) -> StoredLink | None:
    async with connection.cursor(row_factory=class_row(StoredLink)) as cursor:
        await cursor.execute(
            "SELECT id, code, target_url, state, expires_at, version, created_at "
            "FROM links.links WHERE id = %s AND owner_id = %s",
            (link_id, owner_id),
        )
        return await cursor.fetchone()


async def load_owned_link_page(
    connection: psycopg.AsyncConnection,
    *,
    owner_id: UUID,
    state: str | None,
    after: tuple[datetime, UUID] | None,
    limit: int,
) -> list[StoredLink]:
    query = (
        "SELECT id, code, target_url, state, expires_at, version, created_at "
        "FROM links.links WHERE owner_id = %s AND state <> 'deleted'"
    )
    params: tuple[object, ...] = (owner_id,)
    if state is not None:
        query += " AND state = %s"
        params += (state,)
    if after is not None:
        query += " AND (created_at, id) < (%s, %s)"
        params += after
    # A late commit in a range already traversed may first appear on refresh.
    query += " ORDER BY created_at DESC, id DESC LIMIT %s"
    async with connection.cursor(row_factory=class_row(StoredLink)) as cursor:
        await cursor.execute(query, (*params, limit))
        return await cursor.fetchall()


async def load_link_for_update(
    connection, link_id: UUID, *, owner_id: UUID | None
) -> StoredLink | None:
    """An unfiltered lookup (owner_id=None) is reserved for authenticated admin mutations."""
    if connection.info.transaction_status != TransactionStatus.INTRANS:
        raise RuntimeError("Link locking needs the caller's open transaction")
    query = (
        "SELECT id, code, target_url, state, expires_at, version, created_at "
        "FROM links.links WHERE id = %s"
    )
    params = (link_id,)
    if owner_id is not None:
        query += " AND owner_id = %s"
        params += (owner_id,)
    async with connection.cursor(row_factory=class_row(StoredLink)) as cursor:
        await cursor.execute(query + " FOR UPDATE", params)
        return await cursor.fetchone()


async def apply_lifecycle_change(
    connection, current: StoredLink, *, state: str, expires_at: datetime | None
) -> StoredLink:
    """The caller holds FOR UPDATE; no-op changes preserve the current version."""
    if connection.info.transaction_status != TransactionStatus.INTRANS:
        raise RuntimeError("Lifecycle updates need the caller's open transaction")
    if (current.state, current.expires_at) == (state, expires_at):
        return current
    async with connection.cursor(row_factory=class_row(StoredLink)) as cursor:
        await cursor.execute(
            "UPDATE links.links SET state = %s, expires_at = %s, "
            "target_url = CASE WHEN %s = 'deleted' THEN NULL ELSE target_url END, "
            "version = version + 1, updated_at = clock_timestamp() "
            "WHERE id = %s AND version = %s "
            "RETURNING id, code, target_url, state, expires_at, version, created_at",
            (state, expires_at, state, current.id, current.version),
        )
        updated = await cursor.fetchone()
    if updated is None:
        raise RuntimeError("Locked link changed unexpectedly")
    return updated
