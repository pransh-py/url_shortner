"""Validate requested edits, version conditions and the lifecycle transition table."""

import re
from dataclasses import dataclass
from datetime import datetime

from url_shortener.domain.creation import parse_expires_at
from url_shortener.domain.errors import FieldError, ValidationFailed


class MissingVersion(Exception):
    pass


class StaleVersion(Exception):
    pass


class TransitionNotAllowed(Exception):
    pass


@dataclass(frozen=True)
class Patch:
    state: str | None = None
    expires_at: datetime | None = None
    changes_expiry: bool = False


def parse_patch_body(body: object, *, now: datetime) -> Patch:
    if not isinstance(body, dict):
        raise ValidationFailed([FieldError("body", "Must be a JSON object.")])
    errors = []
    if not body or body.keys() - {"state", "expires_at"}:
        errors.append(FieldError("body", "Provide state or expires_at, without other fields."))
    state = body.get("state")
    if "state" in body and (not isinstance(state, str) or state not in {"active", "disabled"}):
        errors.append(FieldError("state", "Must be active or disabled."))
    expiry = None
    try:
        if "expires_at" in body:
            expiry = parse_expires_at(body["expires_at"], now)
    except FieldError as error:
        errors.append(error)
    if errors:
        raise ValidationFailed(errors)
    return Patch(state, expiry, "expires_at" in body)


# An opaque entity-tag can itself contain a comma, so splitting on commas is incorrect.
_TAG = r'(?:W/)?"[\x21\x23-\x7e\x80-\xff]*"'
_TAG_LIST = re.compile(rf"[ \t]*{_TAG}(?:[ \t]*,[ \t]*{_TAG})*[ \t]*")


def require_version_header(header: str | None) -> None:
    if header is None or header.strip() in {"", "*"}:
        raise MissingVersion


def check_version(header: str | None, current: int) -> None:
    require_version_header(header)
    if _TAG_LIST.fullmatch(header) is None:
        raise StaleVersion
    if f'"{current}"' not in re.findall(_TAG, header):
        raise StaleVersion


def owner_target(state: str, patch: Patch) -> str:
    if state not in {"active", "disabled"}:
        raise TransitionNotAllowed
    return patch.state if patch.state is not None else state


def delete_target(state: str) -> str:
    if state not in {"active", "disabled", "deleted"}:
        raise TransitionNotAllowed
    return "deleted"


def admin_target(state: str, action: str) -> str:
    if action == "block" and state in {"active", "disabled", "blocked"}:
        return "blocked"
    if action == "unblock" and state == "blocked":
        return "disabled"
    raise TransitionNotAllowed
