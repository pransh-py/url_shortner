"""Cache data is untrusted, bounded, versioned and independently fresh."""

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from url_shortener.domain.resolution import ResolvedLink
from url_shortener.storage.link_cache import CacheEntry, decode_entry, encode_entry

NOW = datetime(2026, 10, 28, tzinfo=UTC)


def entry():
    return CacheEntry(
        ResolvedLink(uuid4(), "k7m2q9xa", "https://example.com/Docs", "active", None, 1),
        NOW + timedelta(seconds=60),
    )


def test_cache_round_trip_and_exact_freshness_boundary():
    original = entry()
    raw = encode_entry(original)
    assert decode_entry(raw, code="k7m2q9xa", now=NOW.timestamp()) == original
    assert decode_entry(raw, code="k7m2q9xa", now=(NOW + timedelta(seconds=60)).timestamp()) is None
    assert json.loads(raw)["valid_until"].endswith(".000000Z")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("version", True),
        ("version", 0),
        ("version", "1"),
        ("state", "unknown"),
        ("state", []),
        ("target_url", None),
        ("target_url", "https://example.com/\r\nX:evil"),
        ("target_url", "javascript:alert(1)"),
        ("target_url", "https://example.com/a b"),
        ("target_url", "https://example.com/é"),
        ("code", "different"),
        ("link_id", "not-a-uuid"),
        ("expires_at", "2026-10-28T01:00:00"),
        ("valid_until", "2026-10-29T01:00:00+00:00"),
    ],
)
def test_invalid_fields_are_misses(field, value):
    body = json.loads(encode_entry(entry()))
    body[field] = value
    assert decode_entry(json.dumps(body).encode(), code="k7m2q9xa", now=NOW.timestamp()) is None


@pytest.mark.parametrize("raw", [b"[]", b"null", b"{", b"x" * 4097, b'{"a":1,"a":2}'])
def test_invalid_shapes_and_oversized_values_are_misses(raw):
    assert decode_entry(raw, code="k7m2q9xa", now=NOW.timestamp()) is None


def test_exact_fields_and_deleted_null_contract():
    body = json.loads(encode_entry(entry()))
    body["state"] = "deleted"
    assert decode_entry(json.dumps(body).encode(), code="k7m2q9xa", now=NOW.timestamp()) is None
    body["target_url"] = None
    assert decode_entry(json.dumps(body).encode(), code="k7m2q9xa", now=NOW.timestamp()) is not None
    body["extra"] = 1
    assert decode_entry(json.dumps(body).encode(), code="k7m2q9xa", now=NOW.timestamp()) is None
