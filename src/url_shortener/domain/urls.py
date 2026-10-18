"""Validate a destination URL without fetching it; return a header-safe ASCII form."""

import ipaddress
import string
import unicodedata
from urllib.parse import quote

import idna

from url_shortener.domain.errors import FieldError

MAX_URL_LENGTH = 2048
ALLOWED_SCHEMES = ("http", "https")


def _invalid(message: str) -> FieldError:
    return FieldError("url", message)


def _has_forbidden_character(text: str) -> bool:
    # C* = control/format/surrogate/private/unassigned; Z* = any kind of space.
    return "\\" in text or any(unicodedata.category(ch)[0] in "CZ" for ch in text)


def canonical_host(host: str) -> str:
    """Lowercase ASCII host used for storage and own-host comparison."""
    if host.startswith("["):
        literal = host[1:-1]
        if not host.endswith("]") or "%" in literal:  # zone IDs are machine-local
            raise _invalid("Host is not valid.")
        try:
            return f"[{ipaddress.IPv6Address(literal).compressed}]"
        except ValueError:
            raise _invalid("Host is not valid.") from None
    try:
        ascii_host = idna.encode(host, uts46=True).decode("ascii")
    except idna.IDNAError:
        raise _invalid("Host is not valid.") from None  # its message repeats the input
    if ascii_host.rstrip(".").rpartition(".")[2][:1].isdigit():
        # Conservative numeric-host policy: accept strict IPv4 dotted quads only.
        try:
            return str(ipaddress.IPv4Address(ascii_host.rstrip(".")))
        except ValueError:
            raise _invalid("Host is not valid.") from None
    return ascii_host


def _split_authority(authority: str) -> tuple[str, str | None]:
    if "@" in authority:
        raise _invalid("Must not contain a username or password.")
    if authority.startswith("["):
        end = authority.find("]") + 1
        host, after = authority[:end], authority[end:]
        if end == 0 or (after and not after.startswith(":")):
            raise _invalid("Host is not valid.")
        return host, (after[1:] if after else None)
    host, colon, port = authority.partition(":")
    return host, (port if colon else None)


def _canonical_port(port: str | None) -> str:
    if not port:  # absent, or a bare ":" meaning the default port
        return ""
    if not (port.isascii() and port.isdigit()) or not 1 <= int(port) <= 65535:
        raise _invalid("Port must be a number from 1 to 65535.")
    return f":{int(port)}"


def validate_destination(value: object, *, short_host: str) -> str:
    """Return the URL to store, or raise FieldError for field "url"."""
    if not isinstance(value, str):
        raise _invalid("Must be a string.")
    if any(unicodedata.category(ch)[0] == "C" for ch in value):
        raise _invalid("Must not contain control characters.")
    text = value.strip()
    if not text or len(text) > MAX_URL_LENGTH:
        raise _invalid(f"Must be 1 to {MAX_URL_LENGTH} characters.")
    if _has_forbidden_character(text):
        raise _invalid("Must not contain spaces, control characters or backslashes.")
    scheme, separator, remainder = text.partition("://")
    if not separator or scheme.lower() not in ALLOWED_SCHEMES:
        raise _invalid("Must be an absolute http:// or https:// URL.")
    end = min((remainder.find(c) for c in "/?#" if c in remainder), default=len(remainder))
    raw_host, port = _split_authority(remainder[:end])
    host = canonical_host(raw_host)
    if host.rstrip(".") == canonical_host(short_host).rstrip("."):
        raise _invalid("Must not point to this service's own short links.")
    # Keep path/query/fragment exactly; only raw non-ASCII becomes UTF-8 %XX.
    rest = quote(remainder[end:], safe=string.punctuation)
    result = f"{scheme.lower()}://{host}{_canonical_port(port)}{rest}"
    if len(result) > MAX_URL_LENGTH:
        raise _invalid(f"Must be 1 to {MAX_URL_LENGTH} characters.")
    return result
