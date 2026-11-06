from dataclasses import dataclass
from datetime import UTC, datetime

from url_shortener.domain.errors import FieldError, ValidationFailed
from url_shortener.domain.urls import validate_destination

ALLOWED_FIELDS = frozenset({"url", "expires_at"})


@dataclass(frozen=True)
class NewLink:
    url: str
    expires_at: datetime | None = None


def parse_expires_at(value: object, now: datetime) -> datetime | None:
    if value is None:
        return None
    message = "Must be an ISO 8601 date-time with a time zone, or null."
    if not isinstance(value, str):
        raise FieldError("expires_at", message)
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            raise ValueError
        parsed = parsed.astimezone(UTC)
    except ValueError, OverflowError:
        raise FieldError("expires_at", message) from None
    if parsed <= now:
        raise FieldError("expires_at", "Must be in the future.")
    return parsed


def parse_creation_body(body: object, *, short_host: str, now: datetime) -> NewLink:
    """Validate without modifying `body`; the caller fingerprints the original."""
    if not isinstance(body, dict):
        raise ValidationFailed([FieldError("body", "Must be a JSON object.")])
    errors: list[FieldError] = []
    if body.keys() - ALLOWED_FIELDS:
        errors.append(FieldError("body", "Contains unsupported fields."))
    url = expires_at = None
    try:
        if "url" not in body:
            raise FieldError("url", "Is required.")
        url = validate_destination(body["url"], short_host=short_host)
    except FieldError as error:
        errors.append(error)
    try:
        expires_at = parse_expires_at(body.get("expires_at"), now)
    except FieldError as error:
        errors.append(error)
    if errors:
        raise ValidationFailed(errors)
    return NewLink(url=url, expires_at=expires_at)
