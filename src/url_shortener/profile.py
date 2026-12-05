"""Shared deployment rules without importing any service's settings or secrets."""

import ipaddress
import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, model_validator

Environment = Literal["local", "production"]
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
PRODUCTION_HOSTS = {"pg": "postgres", "redis_cache": "redis-cache", "redis_limits": "redis-limits"}


def is_local_host(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def normalize_origin(value: str) -> str:
    try:
        if any(ord(c) <= 32 or ord(c) >= 127 for c in value) or "\\" in value:
            raise ValueError
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        if (
            not host
            or parsed.scheme not in {"http", "https"}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError
        try:
            host = ipaddress.ip_address(host).compressed
        except ValueError:
            if not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?", host):
                raise ValueError from None
            if (
                any(
                    not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
                    for label in host.split(".")
                )
                or len(host) > 253
            ):
                raise ValueError from None
        port = parsed.port
        if port is not None and not 1 <= port <= 65535:
            raise ValueError
        authority = f"[{host}]" if ":" in host else host.lower()
        if port is not None and port != {"http": 80, "https": 443}[parsed.scheme]:
            authority = f"{authority}:{port}"
        return f"{parsed.scheme}://{authority}"
    except ValueError:
        raise ValueError("Origin must be HTTP(S), without credentials or a path.") from None


class ProfileSettings(BaseModel):
    environment: Environment = "local"

    @model_validator(mode="after")
    def profile_boundaries(self):
        production = self.environment == "production"
        for prefix, service in PRODUCTION_HOSTS.items():
            host = getattr(self, f"{prefix}_host", None)
            if host is None:
                continue
            if production:
                if host != service or getattr(self, f"{prefix}_port") != (
                    5432 if prefix == "pg" else 6379
                ):
                    raise ValueError(
                        "Production data connections require private service names and ports"
                    )
            elif host not in LOCAL_HOSTS:
                raise ValueError("The local profile accepts loopback database/Redis hosts only")
        if production and getattr(self, "pg_user", "").endswith("_dev"):
            raise ValueError("Production requires a dedicated database login")
        for name in ("app_origin", "short_origin"):
            origin = getattr(self, name, None)
            if origin is None:
                continue
            parsed = urlsplit(origin)
            host = parsed.hostname
            if not production:
                if not is_local_host(host):
                    raise ValueError(
                        "Must be an HTTP(S) loopback/.localhost origin without a path."
                    )
                continue
            try:
                ipaddress.ip_address(host)
                is_ip = True
            except ValueError:
                is_ip = False
            if (
                parsed.scheme != "https"
                or parsed.port not in {None, 443}
                or is_ip
                or is_local_host(host)
                or "." not in host
            ):
                raise ValueError("Production origins require HTTPS on port443 and a DNS hostname")
        return self
