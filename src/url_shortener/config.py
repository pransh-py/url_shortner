"""Validated local configuration; credentials never appear in representations."""

from typing import Literal

from pydantic import Field, SecretStr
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
