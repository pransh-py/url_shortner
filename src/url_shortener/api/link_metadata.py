"""Public JSON shape of a link (POST result, list items, details); never the owner."""

from datetime import UTC, datetime

from url_shortener.storage.links import StoredLink


def _utc_iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def link_metadata(link: StoredLink, *, short_origin: str, now: datetime) -> dict[str, object]:
    """`short_origin` is the operator-validated base such as "https://s.example.test"."""
    return {
        "id": str(link.id),
        "code": link.code,
        "short_url": f"{short_origin}/{link.code}",
        "url": link.target_url,
        "state": link.state,
        "expires_at": _utc_iso(link.expires_at),
        "is_expired": link.expires_at is not None and link.expires_at <= now,
        "version": link.version,
        "created_at": _utc_iso(link.created_at),
    }
