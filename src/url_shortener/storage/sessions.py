"""PostgreSQL-backed browser attempts and sessions; raw session tokens never enter SQL."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID

IDLE_LIFETIME = timedelta(hours=12)


@dataclass(frozen=True)
class Session:
    id: UUID
    user_id: UUID
    provider: str
    provider_user_id: int
    role: str
    status: str
    login: str | None
    csrf_token: str = field(repr=False)
    revoked_at: datetime | None
    absolute_expires_at: datetime
    last_seen_at: datetime
    now: datetime

    @property
    def live(self) -> bool:
        return (
            self.revoked_at is None
            and self.absolute_expires_at > self.now
            and self.last_seen_at + IDLE_LIFETIME > self.now
        )


async def save_attempt(connection, *, state_hash: bytes, nonce_hash: bytes, verifier: str):
    await connection.execute(
        "INSERT INTO identity.oauth_attempts (state_hash, nonce_hash, code_verifier, expires_at) "
        "VALUES (%s, %s, %s, now() + interval '10 minutes')",
        (state_hash, nonce_hash, verifier),
    )


async def consume_attempt(connection, *, state_hash: bytes, nonce_hash: bytes) -> str | None:
    cursor = await connection.execute(
        "DELETE FROM identity.oauth_attempts "
        "WHERE state_hash = %s AND nonce_hash = %s AND expires_at > clock_timestamp() "
        "RETURNING code_verifier",
        (state_hash, nonce_hash),
    )
    row = await cursor.fetchone()
    return None if row is None else row[0]


async def load_session(connection, token_hash: bytes) -> Session | None:
    cursor = await connection.execute(
        "SELECT s.id, u.id, u.provider, u.provider_user_id, u.role, u.status, u.provider_login, "
        "s.csrf_token, s.revoked_at, s.absolute_expires_at, s.last_seen_at, clock_timestamp() "
        "FROM identity.sessions s JOIN identity.users u ON u.id = s.user_id "
        "WHERE s.token_hash = %s",
        (token_hash,),
    )
    row = await cursor.fetchone()
    return None if row is None else Session(*row)


async def touch_session(connection, session_id: UUID) -> None:
    # A concurrent mutation/revocation owns its lock; a read never queues to touch activity.
    await connection.execute(
        "UPDATE identity.sessions SET last_seen_at = clock_timestamp() "
        "WHERE id = (SELECT id FROM identity.sessions WHERE id = %s "
        "AND revoked_at IS NULL AND absolute_expires_at > clock_timestamp() "
        "AND last_seen_at > clock_timestamp() - interval '12 hours' "
        "AND last_seen_at <= clock_timestamp() - interval '5 minutes' "
        "FOR NO KEY UPDATE SKIP LOCKED)",
        (session_id,),
    )


async def revoke_session(connection, session_id: UUID) -> None:
    await connection.execute(
        "UPDATE identity.sessions SET revoked_at = clock_timestamp() "
        "WHERE id = %s AND revoked_at IS NULL",
        (session_id,),
    )


async def establish_session(connection, identity, *, role: str, token_hash: bytes, csrf: str):
    cursor = await connection.execute(
        "INSERT INTO identity.users (provider, provider_user_id, provider_login, role) "
        "VALUES ('github', %s, %s, %s) "
        "ON CONFLICT (provider, provider_user_id) DO UPDATE "
        "SET provider_login = EXCLUDED.provider_login, role = EXCLUDED.role "
        "RETURNING id, status",
        (identity.id, identity.login, role),
    )
    user_id, status = await cursor.fetchone()
    if status != "active":
        return None
    await connection.execute(
        "INSERT INTO identity.sessions (token_hash, user_id, csrf_token, absolute_expires_at) "
        "VALUES (%s, %s, %s, now() + interval '7 days')",
        (token_hash, user_id, csrf),
    )
    return user_id
