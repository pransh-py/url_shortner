"""Validated local configuration; credentials never appear in representations."""

import ipaddress
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Run local commands from the repository root; environment overrides files."""

    model_config = SettingsConfigDict(
        env_prefix="URLSHORT_",
        env_file=".env",
        env_file_encoding="utf-8",
        secrets_dir=".local/secrets",
        extra="forbid",
        hide_input_in_errors=True,
    )

    environment: Literal["local"] = "local"
    app_origin: str = "http://app.localhost:8000"
    short_origin: str = "http://s.localhost:8000"
    local_fixture_auth: bool = False
    local_fixture_key: SecretStr | None = Field(default=None, repr=False)
    daily_creation_limit: int = Field(default=1000, ge=1, le=2147483647)
    creation_rate_per_minute: int = Field(default=60, ge=1, le=2147483647)

    @field_validator("app_origin", "short_origin")
    @classmethod
    def local_origin(cls, value: str) -> str:
        try:
            if any(ord(c) <= 32 or ord(c) >= 127 for c in value) or "\\" in value:
                raise ValueError
            parsed = urlsplit(value)
            host = parsed.hostname or ""
            local = host == "localhost" or host.endswith(".localhost")
            if not local:
                local = ipaddress.ip_address(host).is_loopback
            if (
                parsed.scheme != "http"
                or not local
                or parsed.username is not None
                or parsed.password is not None
                or parsed.path
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError
            port = parsed.port
            if port is not None and not 1 <= port <= 65535:
                raise ValueError
            return f"http://{parsed.netloc.lower()}"
        except ValueError:
            raise ValueError("Must be an HTTP loopback/.localhost origin without a path.") from None

    @property
    def short_host(self) -> str:
        host = urlsplit(self.short_origin).hostname
        return f"[{host}]" if ":" in host else host

    @model_validator(mode="after")
    def fixture_configuration(self):
        if self.app_origin == self.short_origin:
            raise ValueError("App and short origins must differ.")
        if self.local_fixture_auth and (
            self.local_fixture_key is None or len(self.local_fixture_key.get_secret_value()) < 32
        ):
            raise ValueError("Enabling local fixtures requires a key of at least 32 characters.")
        return self

    pg_host: Literal["127.0.0.1", "localhost", "::1"] = "127.0.0.1"
    pg_port: int = Field(default=15432, ge=1, le=65535)
    pg_db: str = Field(default="url_shortener", pattern=r"^[a-z_][a-z0-9_]*$")
    pg_user: str = Field(default="url_shortener_dev", pattern=r"^[a-z_][a-z0-9_]*$")
    pg_password: SecretStr = Field(min_length=1, repr=False)
    redis_cache_host: Literal["127.0.0.1", "localhost", "::1"] = "127.0.0.1"
    redis_cache_port: int = Field(default=16379, ge=1, le=65535)
    redis_limits_host: Literal["127.0.0.1", "localhost", "::1"] = "127.0.0.1"
    redis_limits_port: int = Field(default=16380, ge=1, le=65535)


def load_settings() -> Settings:
    return Settings()
