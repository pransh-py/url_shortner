"""Cleanup removes only expired receipts and bounds each invocation's work."""

import pytest

import url_shortener.cleanup_receipts as cleanup
from url_shortener.dev_owner import ensure_local_owner
from url_shortener.migrate import apply_migrations

pytestmark = pytest.mark.integration


def test_cleanup_is_bounded_preserves_live_rows_and_cli_is_safe(app_db, monkeypatch, capsys):
    connection, settings = app_db
    apply_migrations(connection)
    owner = ensure_local_owner(connection, environment="local")
    connection.execute(
        "INSERT INTO links.creation_requests "
        "(owner_id,idempotency_key,fingerprint,response_status,response_body,"
        "created_at,expires_at) "
        "SELECT %s,gen_random_uuid(),repeat('a',64),422,'{}',now()-interval '2 days', "
        "now()-interval '1 day' FROM generate_series(1,1001)",
        (owner,),
    )
    connection.execute(
        "INSERT INTO links.creation_requests "
        "(owner_id,idempotency_key,fingerprint,response_status,response_body,expires_at) "
        "VALUES (%s,gen_random_uuid(),repeat('b',64),201,'{}',now()+interval '1 day')",
        (owner,),
    )
    assert cleanup.cleanup_batch(connection) == 1000
    monkeypatch.setattr(cleanup, "load_settings", lambda: settings)
    assert cleanup.main() == 0
    assert "deleted 1 expired creation receipts" in capsys.readouterr().out
    assert connection.execute("SELECT count(*) FROM links.creation_requests").fetchone() == (1,)
    assert cleanup.cleanup_batch(connection) == 0
