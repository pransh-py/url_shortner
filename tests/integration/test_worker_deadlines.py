"""Exercise the pinned driver's actual wait path and a frozen database socket."""

import time
from collections import Counter

import psycopg
import pytest

from tests.integration.test_analytics import worker_settings
from url_shortener.migrate import apply_migrations
from url_shortener.worker.consumer import connect

pytestmark = pytest.mark.integration


def test_installed_driver_uses_bounded_wait_for_execute_commit_and_rollback(
    app_db, postgres_service
):
    observer, base = app_db
    apply_migrations(observer)
    metrics = Counter()
    with connect(worker_settings(base, postgres_service), metrics=metrics) as connection:
        assert psycopg.pq.__impl__ == "binary"
        before = metrics["database_waits"]
        connection.execute("SELECT 1")
        assert metrics["database_waits"] > before
        with connection.transaction():
            connection.execute("SELECT 1")
            before_commit = metrics["database_waits"]
        assert metrics["database_waits"] > before_commit
        try:
            with connection.transaction():
                connection.execute("SELECT 1")
                before_rollback = metrics["database_waits"]
                raise ValueError("rollback this disposable transaction")
        except ValueError:
            pass
        assert metrics["database_waits"] > before_rollback
        assert metrics["database_timeouts"] == 0


def test_client_cap_bounds_frozen_socket_and_discards_unknown_connection(app_db, postgres_service):
    import subprocess

    observer, base = app_db
    apply_migrations(observer)
    metrics = Counter()
    connection = connect(worker_settings(base, postgres_service), metrics=metrics)
    try:
        subprocess.run(
            ["docker", "pause", postgres_service.container], check=True, capture_output=True
        )
        begin = time.monotonic()
        with pytest.raises(psycopg.OperationalError):
            connection.execute("SELECT 1")
        assert 2.3 <= time.monotonic() - begin < 2.9
        assert connection.closed and metrics["database_timeouts"] == 1
    finally:
        subprocess.run(
            ["docker", "unpause", postgres_service.container], check=True, capture_output=True
        )
        connection.close()


def test_server_timeout_precedes_client_timeout(app_db, postgres_service):
    observer, base = app_db
    apply_migrations(observer)
    metrics = Counter()
    connection = connect(worker_settings(base, postgres_service), metrics=metrics)
    try:
        connection.execute("SELECT pg_sleep(1.8)")
        begin = time.monotonic()
        with pytest.raises(psycopg.errors.QueryCanceled):
            connection.execute("SELECT pg_sleep(3)")
        assert 1.8 <= time.monotonic() - begin < 2.4
        assert metrics["database_timeouts"] == 0
    finally:
        connection.close()
