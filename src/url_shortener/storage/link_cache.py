"""Strict expendable mapping format; Redis TTL never replaces the embedded deadline."""

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from url_shortener.domain.codes import is_valid_code
from url_shortener.domain.resolution import ResolvedLink
from url_shortener.storage.redis_guard import RedisUnavailable

MAX_CACHE_BYTES = 4096
FRESH_SECONDS = 60.0
_FIELDS = frozenset(
    {"link_id", "code", "target_url", "state", "expires_at", "version", "valid_until"}
)
_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z")


@dataclass(frozen=True)
class CacheEntry:
    link: ResolvedLink
    valid_until: datetime


def safe_target(value: object) -> bool:
    """Stored destinations were fully validated on creation; guard Location cheaply here."""
    return (
        isinstance(value, str)
        and len(value) <= 2048
        and value.startswith(("http://", "https://"))
        and all(0x21 <= ord(char) <= 0x7E for char in value)
    )


def _iso(value: datetime | None) -> str | None:
    return (
        None
        if value is None
        else value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
    )


def encode_entry(entry: CacheEntry) -> bytes:
    link = entry.link
    return json.dumps(
        {
            "link_id": str(link.link_id),
            "code": link.code,
            "target_url": link.target_url,
            "state": link.state,
            "expires_at": _iso(link.expires_at),
            "version": link.version,
            "valid_until": _iso(entry.valid_until),
        },
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("ascii")


def _object(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError
        result[name] = value
    return result


def _time(value: object) -> datetime:
    if not isinstance(value, str) or _TIME.fullmatch(value) is None:
        raise ValueError
    return datetime.fromisoformat(value)


def decode_entry(raw: bytes, *, code: str, now: float) -> CacheEntry | None:
    if not isinstance(raw, bytes) or len(raw) > MAX_CACHE_BYTES:
        return None
    try:
        body = json.loads(raw, object_pairs_hook=_object)
        if not isinstance(body, dict) or body.keys() != _FIELDS:
            return None
        if body["code"] != code or not is_valid_code(code):
            return None
        identity = UUID(body["link_id"])
        if str(identity) != body["link_id"]:
            return None
        state, target = body["state"], body["target_url"]
        if not isinstance(state, str) or state not in {"active", "disabled", "blocked", "deleted"}:
            return None
        if (state == "deleted" and target is not None) or (
            state != "deleted" and not safe_target(target)
        ):
            return None
        version = body["version"]
        if type(version) is not int or version <= 0:
            return None
        expiry = None if body["expires_at"] is None else _time(body["expires_at"])
        deadline = _time(body["valid_until"])
        if not now < deadline.timestamp() <= now + FRESH_SECONDS + 1:
            return None
        if expiry is not None and expiry.timestamp() > now and deadline > expiry:
            return None
        return CacheEntry(ResolvedLink(identity, code, target, state, expiry, version), deadline)
    except ValueError, TypeError, AttributeError, OverflowError, RecursionError:
        return None


class LinkCache:
    def __init__(self, client, guard, metrics):
        self.client, self.guard, self.metrics = client, guard, metrics

    async def get(self, code: str, *, now: float) -> CacheEntry | None:
        try:
            raw = await self.guard.call(lambda: self.client.get(f"link:v1:{code}"))
        except RedisUnavailable:
            return None
        if raw is None:
            self.metrics["cache_misses"] += 1
            return None
        entry = decode_entry(raw, code=code, now=now)
        self.metrics["cache_hits" if entry is not None else "cache_invalid"] += 1
        return entry

    async def put(self, entry: CacheEntry, *, clock) -> None:
        raw = encode_entry(entry)
        remaining_ms = int((entry.valid_until.timestamp() - clock()) * 1000)
        if remaining_ms <= 0 or len(raw) > MAX_CACHE_BYTES:
            return
        try:
            await self.guard.call(
                lambda: self.client.set(f"link:v1:{entry.link.code}", raw, px=remaining_ms)
            )
        except RedisUnavailable:
            pass

    async def invalidate(self, code: str) -> None:
        try:
            await self.guard.call(lambda: self.client.delete(f"link:v1:{code}"))
        except RedisUnavailable:
            self.metrics["invalidation_failures"] += 1
