from psycopg_pool import AsyncConnectionPool

from url_shortener.config import Settings

POOL_MAX_SIZE = 10
POOL_MAX_WAITING = 50
ACQUIRE_TIMEOUT_SECONDS = 0.1
STATEMENT_TIMEOUT_MS = 1000


def create_pool(settings: Settings, *, redirect: bool = False) -> AsyncConnectionPool:
    return AsyncConnectionPool(
        kwargs={
            "host": settings.pg_host,
            "port": settings.pg_port,
            "dbname": settings.pg_db,
            "user": settings.pg_user,
            "password": settings.pg_password.get_secret_value(),
            "connect_timeout": 2,
            "autocommit": True,
            "options": (
                f"-c statement_timeout={300 if redirect else STATEMENT_TIMEOUT_MS} "
                f"-c application_name=urlshort-{'redirect' if redirect else 'management'}"
            ),
        },
        min_size=1,
        max_size=POOL_MAX_SIZE,
        max_waiting=POOL_MAX_WAITING,
        timeout=ACQUIRE_TIMEOUT_SECONDS,
        open=False,
    )
