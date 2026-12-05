"""Real process death after SQL commit, poison redrive and per-entry deletes."""

import json
import os
import subprocess
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid7

import pytest

from tests.integration.test_analytics import worker_settings
from url_shortener.contracts.events import ResolutionEvent, encode
from url_shortener.migrate import apply_migrations
from url_shortener.worker.consumer import Consumer
from url_shortener.worker.store import record_event

pytestmark = pytest.mark.integration


def test_crash_after_commit_before_delete_redelivers_without_recount(
    app_db,
    postgres_service,
    event_queue,
    tmp_path,
):
    observer, base = app_db
    apply_migrations(observer)
    event = ResolutionEvent(uuid7(), uuid7(), datetime.now(UTC))
    event_queue["client"].send_message(QueueUrl=event_queue["url"], MessageBody=encode(event))
    settings = worker_settings(
        base,
        postgres_service,
        event_queue,
        worker_visibility=5,
        worker_batch_budget=3,
        queue_control_timeout=0.5,
        metrics_path=tmp_path / "metrics.json",
    )
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith(("URLSHORT_", "AWS_"))
    }
    for key, value in settings.model_dump().items():
        if value is None:
            continue
        if hasattr(value, "get_secret_value"):
            value = value.get_secret_value()
        environment["URLSHORT_WORKER_" + key.upper()] = str(value)
    environment.update(
        AWS_EC2_METADATA_DISABLED="true",
        AWS_CONFIG_FILE=os.devnull,
        AWS_SHARED_CREDENTIALS_FILE=os.devnull,
    )
    script = """
import os
from url_shortener.worker.settings import WorkerSettings
import url_shortener.worker.consumer as consumer
real = consumer.record_event
def crash(*args):
    real(*args)
    os._exit(42)
consumer.record_event = crash
consumer.Consumer(WorkerSettings(_env_file=None, _secrets_dir=())).run(once=True)
"""
    child = subprocess.run(
        [sys.executable, "-c", script],
        env=environment,
        cwd=tmp_path,
        capture_output=True,
        timeout=10,
    )
    assert child.returncode == 42
    assert observer.execute("SELECT count FROM analytics.daily_link_clicks").fetchone() == (1,)
    time.sleep(5.1)
    worker = Consumer(settings)
    worker.run(once=True)
    assert worker.metrics["duplicates"] == 1 and worker.metrics["acknowledged"] == 1
    assert observer.execute("SELECT count FROM analytics.daily_link_clicks").fetchone() == (1,)


def test_invalid_events_reach_real_emulator_dlq_without_database_writes(
    app_db,
    postgres_service,
    event_queue,
    tmp_path,
):
    observer, base = app_db
    apply_migrations(observer)
    settings = worker_settings(
        base,
        postgres_service,
        event_queue,
        worker_visibility=5,
        worker_batch_budget=3,
        queue_control_timeout=0.5,
        metrics_path=tmp_path / "metrics.json",
    )
    seed = ResolutionEvent(uuid7(), uuid7(), datetime.now(UTC))
    with postgres_service.connect(user="worker", database=base.pg_db) as connection:
        record_event(connection, seed, settings)
    unknown = json.loads(encode(seed))
    unknown["schema_version"] = 2
    payloads = [
        "{}",
        json.dumps(unknown),
        "x" * 2049,
        encode(replace(seed, event_id=uuid7(), occurred_at=datetime.now(UTC) - timedelta(days=31))),
        encode(
            replace(seed, event_id=uuid7(), occurred_at=datetime.now(UTC) + timedelta(minutes=5))
        ),
        encode(replace(seed, link_id=uuid7())),
    ]
    for body in payloads:
        event_queue["client"].send_message(QueueUrl=event_queue["url"], MessageBody=body)
    for _ in range(6):
        worker = Consumer(settings)
        worker.run(once=True)
        time.sleep(5.1)
    attributes = event_queue["client"].get_queue_attributes(
        QueueUrl=event_queue["dlq"], AttributeNames=["ApproximateNumberOfMessages"]
    )["Attributes"]
    assert int(attributes["ApproximateNumberOfMessages"]) == len(payloads)
    assert observer.execute("SELECT count(*) FROM analytics.click_events").fetchone() == (1,)
    assert observer.execute("SELECT count(*) FROM analytics.daily_link_clicks").fetchone() == (1,)


def test_emulator_long_poll_and_partial_delete(event_queue):
    client, url = event_queue["client"], event_queue["url"]
    begin = time.monotonic()
    assert not client.receive_message(QueueUrl=url, WaitTimeSeconds=1).get("Messages")
    assert 0.8 <= time.monotonic() - begin < 2
    client.send_message(QueueUrl=url, MessageBody="probe")
    message = client.receive_message(QueueUrl=url)["Messages"][0]
    result = client.delete_message_batch(
        QueueUrl=url,
        Entries=[
            {"Id": "valid", "ReceiptHandle": message["ReceiptHandle"]},
            {"Id": "invalid", "ReceiptHandle": "not-a-valid-receipt"},
        ],
    )
    assert {entry["Id"] for entry in result["Successful"]} == {"valid"}
    assert {entry["Id"] for entry in result["Failed"]} == {"invalid"}
