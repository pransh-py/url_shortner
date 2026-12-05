"""Configuration for the independent public redirect service."""

from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from url_shortener.contracts.queue import QueueSettings
from url_shortener.profile import normalize_origin
from url_shortener.runtime import RuntimeSettings

LocalHost = Literal["127.0.0.1", "localhost", "::1"]


class RedirectSettings(RuntimeSettings, QueueSettings, BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="URLSHORT_REDIRECT_",
        env_file=".env.redirect",
        env_file_encoding="utf-8",
        secrets_dir=".local/secrets/redirect",
        extra="forbid",
        hide_input_in_errors=True,
    )

    short_origin: str = "http://s.localhost:8000"

    pg_host: Literal["127.0.0.1", "localhost", "::1", "postgres"] = "127.0.0.1"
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

    redis_cache_host: Literal["127.0.0.1", "localhost", "::1", "redis-cache"] = "127.0.0.1"
    redis_cache_port: int = Field(default=16379, ge=1, le=65535)
    pool_max_size: int = Field(default=10, ge=1, le=20)

    admission_limit: int = Field(default=200, ge=1, le=1000)
    request_deadline: float = Field(default=1, gt=0.1, le=1)
    uvicorn_concurrency: int = Field(default=256, ge=2, le=2048)
    max_flights: int = Field(default=200, ge=1, le=200)
    redis_limits_host: Literal["127.0.0.1", "localhost", "::1", "redis-limits"] = "127.0.0.1"
    redis_limits_port: int = Field(default=16380, ge=1, le=65535)
    redirect_rate_per_minute: int = Field(default=3000, ge=1, le=2147483647)

    @model_validator(mode="after")
    def redirect_budgets(self):
        if self.max_flights > self.admission_limit:
            raise ValueError("Distinct source lookups must fit admission")
        if (
            self.uvicorn_graceful_seconds + self.publisher_drain_seconds + self.pool_close_timeout
            > self.api_shutdown_seconds
        ):
            raise ValueError("HTTP, publisher and pool drain must fit the total budget")
        return self

    publisher_capacity: int = Field(default=10000, ge=1, le=10000)
    publisher_batch_size: int = Field(default=10, ge=1, le=10)
    publisher_flush_seconds: float = Field(default=1, gt=0, le=1)
    publisher_drain_seconds: float = Field(default=5, gt=0, le=5)

    @field_validator("short_origin")
    @classmethod
    def local_origin(cls, value: str) -> str:
        return normalize_origin(value)
