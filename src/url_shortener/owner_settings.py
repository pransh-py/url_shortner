"""Production database-owner jobs cannot load application or OAuth credentials."""

from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from url_shortener.profile import ProfileSettings


class OwnerSettings(ProfileSettings, BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="URLSHORT_OWNER_",
        env_file=None,
        secrets_dir=".local/secrets/owner",
        extra="forbid",
        hide_input_in_errors=True,
    )
    environment: Literal["production"] = "production"
    pg_host: Literal["postgres"] = "postgres"
    pg_port: int = Field(default=5432, ge=1, le=65535)
    pg_db: str = Field(default="url_shortener", pattern=r"^[a-z_][a-z0-9_]*$")
    pg_user: str = Field(default="urlshort_owner", pattern=r"^[a-z_][a-z0-9_]*$")
    pg_password: SecretStr = Field(min_length=1, repr=False)
