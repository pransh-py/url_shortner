"""Configuration for the independent public redirect service."""

from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from url_shortener.config import Settings

LocalHost = Literal["127.0.0.1", "localhost", "::1"]


class RedirectSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="URLSHORT_REDIRECT_",
        env_file=".env.redirect",
        env_file_encoding="utf-8",
        secrets_dir=".local/secrets/redirect",
        extra="forbid",
        hide_input_in_errors=True,
    )

    short_origin: str = "http://s.localhost:8000"

    pg_host: LocalHost = "127.0.0.1"
    pg_port: int = Field(default=15432, ge=1, le=65535)
    pg_db: str = Field(
        default="url_shortener",
        pattern=r"^[a-z_][a-z0-9_]*$",
    )
    pg_user: str = Field(
        default="urlshort_redirect_dev",
        pattern=r"^[a-z_][a-z0-9_]*$",
    )
    pg_password: SecretStr = Field(min_length=1, repr=False)

    redis_cache_host: LocalHost = "127.0.0.1"
    redis_cache_port: int = Field(default=16379, ge=1, le=65535)
    pool_max_size: int = Field(default=10, ge=1, le=20)

    @field_validator("short_origin")
    @classmethod
    def local_origin(cls, value: str) -> str:
        return Settings.local_origin(value)
