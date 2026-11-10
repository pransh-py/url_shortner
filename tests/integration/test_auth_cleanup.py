"""Cleanup is bounded and retains live credentials in isolated PostgreSQL state."""

import hashlib

import pytest

from url_shortener.cleanup_auth import cleanup_auth
from url_shortener.migrate import apply_migrations

pytestmark = pytest.mark.integration


def test_cleanup_bounds_both_tables_and_retains_live_rows(app_db):
    connection, _ = app_db
    apply_migrations(connection)
    user = connection.execute(
        "INSERT INTO identity.users (provider, provider_user_id) "
        "VALUES ('github', 101) RETURNING id"
    ).fetchone()[0]
    for index in range(4):
        hashed = hashlib.sha256(str(index).encode()).digest()
        old = index < 3
        connection.execute(
            "INSERT INTO identity.oauth_attempts "
            "(state_hash, nonce_hash, code_verifier, created_at, expires_at) "
            "VALUES (%s, %s, %s, now() - %s::interval, now() - %s::interval + interval '10 min')",
            (hashed, hashed, "v" * 43, "20 min" if old else "0 min", "20 min" if old else "0 min"),
        )
        connection.execute(
            "INSERT INTO identity.sessions "
            "(token_hash, user_id, csrf_token, created_at, absolute_expires_at) "
            "VALUES (%s, %s, %s, now() - %s::interval, now() - %s::interval + interval '7 days')",
            (hashed, user, "c" * 43, "8 days" if old else "0 days", "8 days" if old else "0 days"),
        )
    assert cleanup_auth(connection, batch_size=2) == (2, 2)
    assert cleanup_auth(connection, batch_size=2) == (1, 1)
    assert cleanup_auth(connection, batch_size=2) == (0, 0)
    assert connection.execute("SELECT count(*) FROM identity.sessions").fetchone() == (1,)
    assert connection.execute("SELECT count(*) FROM identity.oauth_attempts").fetchone() == (1,)
