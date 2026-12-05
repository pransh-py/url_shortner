"""The wire contract deliberately excludes browser and destination information."""

import json
from datetime import UTC, datetime
from uuid import uuid7

import pytest

from url_shortener.contracts.events import InvalidEvent, ResolutionEvent, decode, encode


def test_event_round_trip_and_privacy():
    event = ResolutionEvent(uuid7(), uuid7(), datetime.now(UTC))
    body = encode(event)
    assert decode(body) == event
    assert len(body.encode()) <= 2048
    assert set(json.loads(body)) == {"type", "schema_version", "event_id", "link_id", "occurred_at"}


@pytest.mark.parametrize(
    "body",
    [
        "{}",
        "[]",
        '{"type":"redirect.resolved","type":"other"}',
        "x" * 2049,
    ],
)
def test_untrusted_queue_payload_is_rejected(body):
    with pytest.raises(InvalidEvent):
        decode(body)


def test_unknown_version_noncanonical_ids_and_naive_time_are_rejected():
    event = ResolutionEvent(uuid7(), uuid7(), datetime.now(UTC))
    for key, value in (
        ("schema_version", True),
        ("schema_version", 2),
        ("event_id", str(event.event_id).upper()),
        ("occurred_at", "2026-12-04T01:00:00"),
        ("url", "https://example.com"),
    ):
        data = json.loads(encode(event))
        data[key] = value
        with pytest.raises(InvalidEvent):
            decode(json.dumps(data))
