"""Single-connection, bounded-batch SQS consumer. Queue delivery is at least once."""

import json
import os
import random
import signal
import threading
import time
from collections import Counter
from pathlib import Path

import psycopg

from url_shortener.contracts.events import InvalidEvent, decode
from url_shortener.contracts.queue import sqs_client
from url_shortener.storage.permissions import validate_runtime_role_sync
from url_shortener.worker.db import WorkerConnection
from url_shortener.worker.store import RejectedEvent, record_event


def connect(settings, *, metrics=None):
    connection = WorkerConnection.connect(
        host=settings.pg_host,
        port=settings.pg_port,
        dbname=settings.pg_db,
        user=settings.pg_user,
        password=settings.pg_password.get_secret_value(),
        autocommit=True,
        connect_timeout=2,
        options=(
            f"-c statement_timeout={settings.worker_statement_timeout_ms} "
            "-c lock_timeout=1000 -c application_name=urlshort-worker"
        ),
    )
    connection.statement_cap = settings.worker_client_timeout
    connection.metrics = metrics
    try:
        with connection.deadline(time.monotonic() + connection.statement_cap):
            validate_runtime_role_sync(connection, service="worker")
    except Exception:
        connection.close()
        raise
    return connection


class Consumer:
    def __init__(self, settings, *, receiver=None, control=None):
        self.settings = settings
        self.receiver = receiver or sqs_client(settings, receive=True)
        self.control = control or sqs_client(settings)
        self.stop = threading.Event()
        self.stop_at = None
        self.metrics = Counter()
        self.connection = None

    def request_stop(self, *_):
        if not self.stop.is_set():
            self.stop_at = time.monotonic() + self.settings.worker_stop_budget
            self.stop.set()

    def snapshot(self):
        values = {
            **self.metrics,
            "snapshot_at": time.time(),
            "pid": os.getpid(),
            "stopping": int(self.stop.is_set()),
        }
        try:
            target = Path(self.settings.metrics_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
            temporary.write_text(json.dumps(values, separators=(",", ":")))
            temporary.chmod(0o600)
            temporary.replace(target)
        except OSError:
            self.metrics["snapshot_errors"] += 1
            # No file path, exception text or data. A missing/stale snapshot also
            # makes the independent alarm command fail, even if this write fails.
            print('{"event":"worker_snapshot_failed"}', flush=True)

    def database_ready(self):
        try:
            if self.connection is None or self.connection.closed:
                self.connection = connect(self.settings, metrics=self.metrics)
            with self.connection.deadline(time.monotonic() + self.connection.statement_cap):
                self.connection.execute("SELECT 1")
            self.metrics["database_ready"] = 1
            return True
        except Exception:
            if self.connection is not None:
                self.connection.close()
            self.connection = None
            self.metrics["database_ready"] = 0
            self.metrics["database_errors"] += 1
            return False

    def process(self, messages):
        deadline = time.monotonic() + self.settings.worker_batch_budget
        receipts = []
        for index, message in enumerate(messages):
            reserve = self.settings.queue_connect_timeout + self.settings.queue_control_timeout
            tx_deadline = min(deadline, self.stop_at - reserve if self.stop_at else deadline)
            if tx_deadline - time.monotonic() < self.connection.statement_cap:
                break
            try:
                event = decode(message.get("Body"))
                with self.connection.deadline(tx_deadline):
                    fresh = record_event(self.connection, event, self.settings)
                self.metrics["recorded" if fresh else "duplicates"] += 1
                self.metrics["last_occurred_at"] = max(
                    self.metrics["last_occurred_at"], event.occurred_at.timestamp()
                )
                receipts.append({"Id": str(index), "ReceiptHandle": message["ReceiptHandle"]})
            except InvalidEvent:
                self.metrics["invalid_events"] += 1
            except RejectedEvent as error:
                self.metrics[str(error)] += 1
            except psycopg.Error:
                self.metrics["database_errors"] += 1
                break
        if receipts:
            # A committed event can safely reappear if this control call fails.
            if (
                self.stop_at is not None
                and time.monotonic()
                + self.settings.queue_connect_timeout
                + self.settings.queue_control_timeout
                > self.stop_at
            ):
                return
            try:
                result = self.control.delete_message_batch(
                    QueueUrl=self.settings.queue_url, Entries=receipts
                )
                expected = {entry["Id"] for entry in receipts}
                successes = {item.get("Id") for item in result.get("Successful", [])}
                failed = {item.get("Id") for item in result.get("Failed", [])}
                if not successes <= expected or successes & failed:
                    successes = set()
                self.metrics["acknowledged"] += len(successes)
                self.metrics["delete_failures"] += len(expected - successes)
            except Exception:
                self.metrics["delete_failures"] += len(receipts)

    def run(self, *, once=False):
        failures = 0
        try:
            while not self.stop.is_set():
                # Do not consume the queue's five delivery attempts during a DB outage.
                healthy = self.database_ready()
                if self.stop.is_set():
                    break
                if healthy:
                    try:
                        self.snapshot()
                        result = self.receiver.receive_message(
                            QueueUrl=self.settings.queue_url,
                            MaxNumberOfMessages=self.settings.worker_batch_size,
                            WaitTimeSeconds=self.settings.worker_long_poll,
                            VisibilityTimeout=self.settings.worker_visibility,
                            MessageSystemAttributeNames=[
                                "ApproximateReceiveCount",
                                "SentTimestamp",
                            ],
                        )
                        self.metrics["queue_ready"] = 1
                        self.metrics["receive_calls"] += 1
                        messages = result.get("Messages", [])
                        self.metrics["received"] += len(messages)
                        # A long poll returning after SIGTERM must leave its messages alone.
                        if self.stop.is_set():
                            break
                        self.process(messages)
                        failures = 0
                    except Exception:
                        self.metrics["queue_ready"] = 0
                        self.metrics["queue_errors"] += 1
                        healthy = False
                self.snapshot()
                if once:
                    break
                if not healthy:
                    failures = min(failures + 1, 8)
                    self.stop.wait(
                        random.uniform(0.1, min(2**failures, self.settings.worker_backoff_max))
                    )
        finally:
            if self.connection is not None:
                self.connection.close()
            self.receiver.close()
            self.control.close()
            self.snapshot()

    def install_signals(self):
        for name in (signal.SIGTERM, signal.SIGINT):
            signal.signal(name, self.request_stop)
