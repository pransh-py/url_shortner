"""Separate worker credentials and finite queue/database budgets."""

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from url_shortener.contracts.queue import QueueSettings


class WorkerSettings(QueueSettings, BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="URLSHORT_WORKER_",
        env_file=".env.worker",
        extra="forbid",
        secrets_dir=".local/secrets/worker",
        hide_input_in_errors=True,
    )
    queue_retention_check: Literal["required", "emulator_unsupported"] = "required"
    pg_host: Literal["127.0.0.1", "localhost", "::1", "postgres"] = "127.0.0.1"
    pg_port: int = Field(default=15432, ge=1, le=65535)
    pg_db: str = Field(default="url_shortener", pattern=r"^[a-z_][a-z0-9_]*$")
    pg_user: str = Field(default="urlshort_worker_dev", pattern=r"^[a-z_][a-z0-9_]*$")
    pg_password: SecretStr = Field(min_length=1, repr=False)
    worker_long_poll: int = Field(default=20, ge=0, le=20)
    worker_receive_timeout: float = Field(default=25, gt=0, le=25)
    worker_visibility: int = Field(default=30, ge=1, le=43200)
    worker_batch_size: int = Field(default=10, ge=1, le=10)
    worker_batch_budget: float = Field(default=10, gt=0, le=10)
    worker_stop_budget: float = Field(default=20, gt=0, le=20)
    worker_backoff_max: float = Field(default=5, ge=0.1, le=30)
    worker_statement_timeout_ms: int = Field(default=2000, ge=100, le=2000)
    worker_client_timeout: float = Field(default=2.5, gt=0, le=2.5)
    cleanup_client_timeout: float = Field(default=5.5, gt=5, le=5.5)
    # Four-day source + fourteen-day DLQ retention must stay below acceptance.
    # Cleanup keeps an additional day so no bounded in-flight transaction can
    # accept an event while cleanup concurrently removes its deduplication row.
    raw_retention_days: int = Field(default=30, ge=16, le=30)
    aggregate_retention_days: int = Field(default=365, ge=30, le=365)
    event_future_allowance_seconds: int = Field(default=60, ge=0, le=60)
    metrics_path: Path = Path(".local/run/worker-metrics.json")

    @model_validator(mode="after")
    def budgets(self):
        if self.environment == "production" and self.queue_retention_check != "required":
            raise ValueError("Production requires verified queue retention")
        if self.worker_receive_timeout <= self.worker_long_poll:
            raise ValueError("Receive timeout must exceed the long poll")
        if self.worker_client_timeout <= self.worker_statement_timeout_ms / 1000:
            raise ValueError("Client timeout must exceed the server statement timeout")
        if self.worker_batch_budget <= self.worker_client_timeout:
            raise ValueError("Batch budget must exceed one client statement cap")
        if self.worker_visibility <= self.worker_batch_budget + self.queue_control_timeout:
            raise ValueError("Visibility must exceed processing and delete budgets")
        if self.aggregate_retention_days < self.raw_retention_days:
            raise ValueError("Aggregate retention must cover raw retention")
        return self
