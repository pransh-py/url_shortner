"""An allowed GET prepared a redirect; it does not prove a destination visit."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

MAX_EVENT_BYTES = 2048
FIELDS = frozenset({"type", "schema_version", "event_id", "link_id", "occurred_at"})


class InvalidEvent(ValueError):
    """A message is not the supported, privacy-minimal wire contract."""


@dataclass(frozen=True)
class ResolutionEvent:
    event_id: UUID
    link_id: UUID
    occurred_at: datetime


def encode(event: ResolutionEvent) -> str:
    if event.occurred_at.tzinfo is None:
        raise InvalidEvent("An event needs a timezone")
    return json.dumps(
        {
            "type": "redirect.resolved",
            "schema_version": 1,
            "event_id": str(event.event_id),
            "link_id": str(event.link_id),
            "occurred_at": event.occurred_at.astimezone(UTC).isoformat(timespec="microseconds"),
        },
        separators=(",", ":"),
    )


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidEvent("Duplicate field")
        result[key] = value
    return result


def decode(body: str) -> ResolutionEvent:
    try:
        if not isinstance(body, str) or len(body.encode("utf-8")) > MAX_EVENT_BYTES:
            raise ValueError
        value = json.loads(body, object_pairs_hook=_unique)
        if not isinstance(value, dict) or value.keys() != FIELDS:
            raise ValueError
        if value["type"] != "redirect.resolved" or type(value["schema_version"]) is not int:
            raise ValueError
        if value["schema_version"] != 1:
            raise ValueError
        event = ResolutionEvent(
            UUID(value["event_id"]),
            UUID(value["link_id"]),
            datetime.fromisoformat(value["occurred_at"]),
        )
        # Round-trip checks reject naive dates, alternate UUID spellings and non-UTC dates.
        if json.loads(encode(event)) != value:
            raise ValueError
        return event
    except ValueError, TypeError, KeyError, OverflowError, AttributeError:
        raise InvalidEvent("Invalid resolution event") from None
