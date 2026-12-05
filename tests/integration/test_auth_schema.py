"""Upgrade an existing link database without replacing its identity or links."""

import pytest

from url_shortener.migrate import apply_migrations, load_migrations

pytestmark = pytest.mark.integration


def test_auth_upgrade_preserves_existing_link_and_is_repeatable(app_db):
    connection, _ = app_db
    apply_migrations(connection, load_migrations()[:1])
    owner = connection.execute(
        "INSERT INTO identity.users (provider, provider_user_id) VALUES ('local', 1) RETURNING id"
    ).fetchone()[0]
    link = connection.execute(
        "INSERT INTO links.links (code, owner_id, target_url) "
        "VALUES ('abc12345', %s, 'https://example.com/docs') RETURNING id",
        (owner,),
    ).fetchone()[0]
    assert apply_migrations(connection) == [
        "0002_auth_sessions",
        "0003_service_roles",
        "0004_analytics",
    ]
    assert apply_migrations(connection) == []
    assert connection.execute(
        "SELECT owner_id, target_url FROM links.links WHERE id = %s", (link,)
    ).fetchone() == (owner, "https://example.com/docs")
    assert connection.execute(
        "SELECT to_regclass('identity.sessions'), to_regclass('identity.oauth_attempts')"
    ).fetchone() == ("identity.sessions", "identity.oauth_attempts")
