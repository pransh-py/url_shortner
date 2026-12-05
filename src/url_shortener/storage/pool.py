from psycopg_pool import AsyncConnectionPool

from url_shortener.config import ManagementSettings
from url_shortener.redirector.settings import RedirectSettings
from url_shortener.storage.db import BoundedAsyncConnection
from url_shortener.storage.permissions import RuntimeRoleError, Service, validate_runtime_role

POOL_MAX_SIZE = 10
POOL_MAX_WAITING = 50
ACQUIRE_TIMEOUT_SECONDS = 0.1
STATEMENT_TIMEOUT_MS = 1000


def create_pool(
    settings: ManagementSettings | RedirectSettings,
    *,
    service: Service,
    metrics,
    max_size: int,
) -> AsyncConnectionPool:
    if service not in ("management", "redirect") or not 1 <= max_size <= 20:
        raise ValueError("Invalid runtime pool configuration")

    statement_timeout_ms = 300 if service == "redirect" else STATEMENT_TIMEOUT_MS

    async def configure(connection):
        connection.default_wait_cap = statement_timeout_ms / 1000 + 0.5
        connection.bound_metrics = metrics
        try:
            await validate_runtime_role(connection, service=service)
        except RuntimeRoleError:
            metrics["runtime_role_rejections"] += 1
            raise

    return AsyncConnectionPool(
        connection_class=BoundedAsyncConnection,
        kwargs={
            "host": settings.pg_host,
            "port": settings.pg_port,
            "dbname": settings.pg_db,
            "user": settings.pg_user,
            "password": settings.pg_password.get_secret_value(),
            "connect_timeout": 2,
            "autocommit": True,
            "options": (
                f"-c statement_timeout={statement_timeout_ms} "
                f"-c application_name=urlshort-{service}"
            ),
        },
        min_size=1,
        max_size=max_size,
        max_waiting=settings.pool_max_waiting,
        timeout=settings.pool_acquire_timeout,
        open=False,
        configure=configure,
    )
