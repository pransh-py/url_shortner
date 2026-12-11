"""Kill/freeze real SQL transactions and stop a real long-polling consumer."""

import json
import subprocess
import sys
import time
from datetime import UTC, datetime
from uuid import uuid7

import pytest

from tests.integration.test_analytics import worker_settings
from tests.support.worker_process import environment
from url_shortener.contracts.events import ResolutionEvent, encode
from url_shortener.migrate import apply_migrations
from url_shortener.worker.consumer import Consumer

pytestmark = pytest.mark.integration


def setup(app_db, service, queue, tmp_path):
    observer, base = app_db
    apply_migrations(observer)
    event = ResolutionEvent(uuid7(), uuid7(), datetime.now(UTC))
    settings = worker_settings(
        base,
        service,
        queue,
        worker_visibility=5,
        worker_batch_budget=3,
        queue_control_timeout=0.5,
        metrics_path=tmp_path / "metrics.json",
    )
    return observer, event, settings


def assert_one_after_redelivery(observer, settings):
    time.sleep(5.1)
    worker = Consumer(settings)
    worker.run(once=True)
    assert observer.execute("SELECT count(*) FROM analytics.click_events").fetchone() == (1,)
    assert observer.execute("SELECT count FROM analytics.daily_link_clicks").fetchone() == (1,)


def test_sigkill_mid_transaction_rolls_back_and_replays_once(
    app_db, postgres_service, event_queue, tmp_path
):
    observer, event, settings = setup(app_db, postgres_service, event_queue, tmp_path)
    observer.execute("BEGIN")
    observer.execute("LOCK TABLE analytics.daily_link_clicks IN ACCESS EXCLUSIVE MODE")
    event_queue["client"].send_message(QueueUrl=event_queue["url"], MessageBody=encode(event))
    child = subprocess.Popen(
        [sys.executable, "-m", "url_shortener.worker", "--once"],
        cwd=tmp_path,
        env=environment(settings),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 5
        while True:
            observer.execute("SELECT pg_stat_clear_snapshot()")
            blocked = observer.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() "
                "AND application_name='urlshort-worker' AND wait_event_type='Lock' "
                "AND query LIKE 'INSERT INTO analytics.daily_link_clicks%%'"
            ).fetchone()[0]
            if blocked:
                break
            assert time.monotonic() < deadline
            time.sleep(0.02)
        child.kill()
        assert child.wait(timeout=5) < 0
    finally:
        observer.execute("ROLLBACK")
        if child.poll() is None:
            child.kill()
            child.wait()
    assert observer.execute("SELECT count(*) FROM analytics.click_events").fetchone() == (0,)
    assert_one_after_redelivery(observer, settings)


def test_frozen_backend_mid_transaction_is_bounded_and_replays_once(
    app_db,
    postgres_service,
    event_queue,
    tmp_path,
):
    observer, event, settings = setup(app_db, postgres_service, event_queue, tmp_path)
    event_queue["client"].send_message(QueueUrl=event_queue["url"], MessageBody=encode(event))
    script = """
import subprocess
import time
from pathlib import Path
from url_shortener.worker.db import WorkerConnection
from url_shortener.worker.consumer import Consumer
from url_shortener.worker.settings import WorkerSettings
original = WorkerConnection.execute
def pause_after_insert(self, query, *args, **kwargs):
    cursor = original(self, query, *args, **kwargs)
    if str(query).startswith("INSERT INTO analytics.click_events"):
        subprocess.run(["docker", "pause", CONTAINER], check=True, capture_output=True)
        Path("postgres-paused").write_text(str(time.monotonic()))
    return cursor
WorkerConnection.execute = pause_after_insert
Consumer(WorkerSettings(_env_file=None, _secrets_dir=())).run(once=True)
""".replace("CONTAINER", repr(postgres_service.container))
    paused = tmp_path / "postgres-paused"
    child = subprocess.Popen(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=environment(settings),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        # Bound cold startup separately from the worker's response to a frozen database.
        deadline = time.monotonic() + 8
        while not paused.exists():
            assert child.poll() is None, "Worker exited before pausing PostgreSQL"
            assert time.monotonic() < deadline, "Worker did not reach the database pause"
            time.sleep(0.02)
        assert child.wait(timeout=5) == 0
        assert time.monotonic() - float(paused.read_text()) < 5
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        subprocess.run(
            ["docker", "unpause", postgres_service.container],
            check=paused.exists(),
            capture_output=True,
        )
    metrics = json.loads(settings.metrics_path.read_text())
    assert metrics["database_timeouts"] >= 1 and metrics.get("acknowledged", 0) == 0
    assert observer.execute("SELECT count(*) FROM analytics.click_events").fetchone() == (0,)
    assert_one_after_redelivery(observer, settings)


def test_sigterm_during_long_poll_leaves_returned_messages_unacknowledged(
    app_db,
    postgres_service,
    event_queue,
    tmp_path,
):
    observer, event, settings = setup(app_db, postgres_service, event_queue, tmp_path)
    settings = settings.model_copy(update={"worker_long_poll": 20})
    child = subprocess.Popen(
        [sys.executable, "-m", "url_shortener.worker"],
        cwd=tmp_path,
        env=environment(settings),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 5
        while not settings.metrics_path.exists():
            assert child.poll() is None and time.monotonic() < deadline
            time.sleep(0.05)
        time.sleep(0.2)
        child.terminate()
        begin = time.monotonic()
        event_queue["client"].send_message(QueueUrl=event_queue["url"], MessageBody=encode(event))
        assert child.wait(timeout=26) == 0
        assert time.monotonic() - begin < 25.3
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
    snapshot = json.loads(settings.metrics_path.read_text())
    assert snapshot["stopping"] == 1 and snapshot.get("acknowledged", 0) == 0
    assert observer.execute("SELECT count(*) FROM analytics.click_events").fetchone() == (0,)
    assert_one_after_redelivery(observer, settings.model_copy(update={"worker_long_poll": 0}))
