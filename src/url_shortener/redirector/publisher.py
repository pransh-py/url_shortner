"""Bounded, lossy handoff: queue/network work never runs in an HTTP handler."""

import asyncio
import queue
import random
import threading
import time
from collections import Counter
from datetime import UTC, datetime
from uuid import uuid7

from url_shortener.contracts.events import ResolutionEvent, encode


class EventPublisher:
    def __init__(
        self,
        client,
        queue_url,
        *,
        capacity=10000,
        batch_size=10,
        flush_seconds=1.0,
        connect_timeout=1,
        read_timeout=2,
        start=True,
        sleep=time.sleep,
    ):
        self.client, self.queue_url = client, queue_url
        self.buffer = queue.Queue(maxsize=capacity)
        self.batch_size, self.flush_seconds = batch_size, flush_seconds
        self.call_budget = connect_timeout + read_timeout
        self.sleep = sleep
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.counts = Counter()
        self.deadline = None
        self.inflight = 0
        self.abandoned = False
        self.thread = threading.Thread(target=self._run, name="redirect-events", daemon=True)
        if start:
            self.thread.start()

    def offer(self, link_id) -> bool:
        event = ResolutionEvent(uuid7(), link_id, datetime.now(UTC))
        with self.lock:
            self.counts["offered"] += 1
            if self.stop.is_set():
                self.counts["dropped_shutdown"] += 1
                return False
            try:
                self.buffer.put_nowait(event)
            except queue.Full:
                self.counts["dropped_overflow"] += 1
                return False
            return True

    def _count(self, name, amount):
        with self.lock:
            if not self.abandoned:
                self.counts[name] += amount
                self.inflight -= amount

    def _take(self):
        # Dequeue and accounting share one lock. Never hold it across a blocking
        # get: offer() runs in the HTTP event loop and must not wait for a flush.
        with self.lock:
            if self.abandoned:
                return None
            try:
                event = self.buffer.get_nowait()
            except queue.Empty:
                return None
            self.inflight += 1
            return event

    def _send(self, batch, *, tracked=False):
        entries = [{"Id": str(i), "MessageBody": encode(event)} for i, event in enumerate(batch)]
        with self.lock:
            if self.abandoned:
                return
            if not tracked:
                self.inflight += len(entries)
        for attempt in range(2):
            jitter = random.uniform(0.05, 0.25) if attempt else 0
            if (
                self.deadline is not None
                and time.monotonic() + self.call_budget + jitter > self.deadline
            ):
                self._count("dropped_shutdown", len(entries))
                return
            if jitter:
                self.sleep(jitter)
            try:
                result = self.client.send_message_batch(QueueUrl=self.queue_url, Entries=entries)
                expected = {entry["Id"] for entry in entries}
                successes = {item.get("Id") for item in result.get("Successful", [])}
                failures = {item.get("Id"): item for item in result.get("Failed", [])}
                # Unknown/missing/overlapping response IDs are uncertain, not proof of delivery.
                if (
                    not successes <= expected
                    or not failures.keys() <= expected
                    or successes & failures.keys()
                ):
                    successes, failures = set(), {}
                rejected = {
                    key for key, item in failures.items() if item.get("SenderFault") is True
                }
                self._count("published", len(successes))
                self._count("dropped_send", len(rejected))
                entries = [e for e in entries if e["Id"] not in successes | rejected]
            except Exception:
                # A transport failure may follow acceptance. Retrying the same IDs is safe
                # because the consumer deduplicates; don't log driver URLs or bodies.
                pass
            if not entries:
                return
        self._count("dropped_send", len(entries))

    def _run(self):
        try:
            while not self.stop.is_set() or not self.buffer.empty():
                first = self._take()
                if first is None:
                    self.stop.wait(0.01)
                    continue
                batch = [first]
                flush = time.monotonic() + self.flush_seconds
                while len(batch) < self.batch_size:
                    event = self._take()
                    if event is not None:
                        batch.append(event)
                    else:
                        if self.stop.is_set() or time.monotonic() >= flush:
                            break
                        self.stop.wait(min(0.01, max(0, flush - time.monotonic())))
                self._send(batch, tracked=True)
        except BaseException:
            with self.lock:
                self.counts["thread_errors"] += 1
            raise
        finally:
            self.client.close()

    def snapshot(self):
        with self.lock:
            values = dict(self.counts)
            values["inflight"] = self.inflight
            values["publisher_alive"] = int(self.thread.is_alive())
            with self.buffer.mutex:
                values["buffer_depth"] = len(self.buffer.queue)
                oldest = self.buffer.queue[0].occurred_at if self.buffer.queue else None
            values["oldest_buffer_age_seconds"] = (
                max(0, (datetime.now(UTC) - oldest).total_seconds()) if oldest else 0
            )
            return values

    async def aclose(self, *, budget=5.0):
        self.deadline = time.monotonic() + budget
        self.stop.set()
        if self.thread.ident is not None:
            await asyncio.to_thread(self.thread.join, max(0, self.deadline - time.monotonic()))
        with self.lock:
            if self.thread.is_alive():
                self.counts["unknown_at_shutdown"] += self.inflight
                self.inflight = 0
                self.abandoned = True
            while True:
                try:
                    self.buffer.get_nowait()
                except queue.Empty:
                    break
                self.counts["dropped_shutdown"] += 1
