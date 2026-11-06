"""Link responses preserve stored values and expose the exact UTC JSON contract."""

from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID

import pytest

from url_shortener.api.link_metadata import link_metadata
from url_shortener.storage.links import StoredLink

NOW = datetime(2030, 1, 1, 12, tzinfo=UTC)


def record(expires_at):
    return StoredLink(
        id=UUID(int=1),
        code="k7m2q9xa",
        target_url="https://example.com/Docs/A%2Fb?b=2&a=1#Frag",
        state="active",
        expires_at=expires_at,
        version=7,
        created_at=datetime(2030, 1, 1, 14, tzinfo=timezone(timedelta(hours=2))),
    )


def test_exact_public_fields_in_utc():
    expires_at = datetime(2030, 1, 1, 15, tzinfo=timezone(timedelta(hours=2)))
    result = link_metadata(record(expires_at), short_origin="https://s.example.test", now=NOW)
    assert result == {
        "id": str(UUID(int=1)),
        "code": "k7m2q9xa",
        "short_url": "https://s.example.test/k7m2q9xa",
        "url": "https://example.com/Docs/A%2Fb?b=2&a=1#Frag",
        "state": "active",
        "expires_at": "2030-01-01T13:00:00Z",
        "is_expired": False,
        "version": 7,
        "created_at": "2030-01-01T12:00:00Z",
    }


@pytest.mark.parametrize(
    ("expires_at", "is_expired"), [(NOW, True), (None, False)], ids=["boundary", "no-expiry"]
)
def test_expired_at_or_before_now(expires_at, is_expired):
    result = link_metadata(record(expires_at), short_origin="https://s.example.test", now=NOW)
    assert result["is_expired"] is is_expired
    if expires_at is None:
        assert result["expires_at"] is None
