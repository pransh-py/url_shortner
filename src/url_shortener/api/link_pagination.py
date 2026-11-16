"""Validate list options and encode a position in the owner index."""

import re
from base64 import urlsafe_b64decode, urlsafe_b64encode
from datetime import UTC, datetime, timedelta
from struct import Struct
from uuid import UUID

from starlette.datastructures import QueryParams

from url_shortener.api.problems import Problem

CURSOR_VERSION = 1
CURSOR = Struct(">Bq16s")
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def encode_cursor(created_at: datetime, link_id: UUID) -> str:
    microseconds = (created_at - EPOCH) // timedelta(microseconds=1)
    data = CURSOR.pack(CURSOR_VERSION, microseconds, link_id.bytes)
    return urlsafe_b64encode(data).decode("ascii").rstrip("=")


def decode_cursor(value: str) -> tuple[datetime, UUID]:
    try:
        if not re.fullmatch(r"[A-Za-z0-9_-]{34}", value):
            raise ValueError
        version, microseconds, id_bytes = CURSOR.unpack(urlsafe_b64decode(value + "=="))
        created_at = EPOCH + timedelta(microseconds=microseconds)
        link_id = UUID(bytes=id_bytes)
        if version != CURSOR_VERSION or encode_cursor(created_at, link_id) != value:
            raise ValueError
    except OverflowError, ValueError:
        raise Problem(400, "invalid_cursor", "The page cursor is invalid.") from None
    return created_at, link_id


def list_options(params: QueryParams) -> tuple[int, str | None, tuple[datetime, UUID] | None]:
    if params.keys() - {"limit", "cursor", "state"} or len(params.multi_items()) != len(params):
        raise Problem(400, "invalid_query", "Use only limit, cursor, and state, each at most once.")
    raw_limit = params.get("limit", "20")
    if not re.fullmatch(r"[0-9]{1,3}", raw_limit) or not 1 <= (limit := int(raw_limit)) <= 100:
        raise Problem(400, "invalid_query", "The page limit must be an integer from 1 to 100.")
    state = params.get("state")
    if state is not None and state not in {"active", "disabled", "blocked"}:
        raise Problem(400, "invalid_query", "The state must be active, disabled, or blocked.")
    raw_cursor = params.get("cursor")
    return limit, state, decode_cursor(raw_cursor) if raw_cursor is not None else None
