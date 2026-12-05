"""Partial SQS success retries only uncertain/failed entries, with stable IDs."""

from datetime import UTC, datetime
from uuid import uuid7

from url_shortener.contracts.events import ResolutionEvent
from url_shortener.redirector.publisher import EventPublisher


class Client:
    def __init__(self):
        self.calls = []

    def send_message_batch(self, **kwargs):
        self.calls.append(kwargs["Entries"])
        if len(self.calls) == 1:
            return {"Successful": [{"Id": "0"}], "Failed": [{"Id": "1", "SenderFault": False}]}
        return {"Successful": [{"Id": "1"}]}


def test_partial_failure_retries_only_failed_entry():
    client = Client()
    publisher = EventPublisher(client, "local-test", start=False, sleep=lambda _: None)
    batch = [ResolutionEvent(uuid7(), uuid7(), datetime.now(UTC)) for _ in range(2)]
    publisher._send(batch)
    assert [len(call) for call in client.calls] == [2, 1]
    assert client.calls[1][0] == client.calls[0][1]
    assert publisher.snapshot()["published"] == 2


def test_overflow_does_not_wait_or_grow_the_buffer():
    publisher = EventPublisher(Client(), "local-test", capacity=2, start=False)
    assert publisher.offer(uuid7())
    assert publisher.offer(uuid7())
    assert not publisher.offer(uuid7())
    assert publisher.snapshot()["buffer_depth"] == 2
    assert publisher.snapshot()["dropped_overflow"] == 1
