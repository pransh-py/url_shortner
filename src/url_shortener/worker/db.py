"""A frozen backend cannot enforce its own SQL timeout: bound the client wait too."""

import time
from contextlib import contextmanager

import psycopg


class WorkerConnection(psycopg.Connection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.statement_cap = 2.5
        self.wait_deadline = None
        self.metrics = None

    @contextmanager
    def deadline(self, at):
        previous = self.wait_deadline
        self.wait_deadline = min(previous, at) if previous is not None else at
        try:
            yield
        finally:
            self.wait_deadline = previous

    def wait(self, gen, interval=0.1, timeout=None):
        limits = [self.statement_cap]
        if timeout is not None:
            limits.append(timeout)
        if self.wait_deadline is not None:
            limits.append(self.wait_deadline - time.monotonic())
        effective = min(limits)
        begin = time.monotonic()
        if self.metrics is not None:
            self.metrics["database_waits"] += 1
        try:
            if effective <= 0:
                raise psycopg.OperationalError("Worker database deadline exceeded")
            return super().wait(gen, interval=interval, timeout=effective)
        except BaseException:
            if self.metrics is not None and time.monotonic() - begin >= effective:
                self.metrics["database_timeouts"] += 1
            # A timeout during COMMIT has an unknown outcome. Never reuse that
            # connection or acknowledge its event; redelivery resolves it safely.
            self.close()
            raise
