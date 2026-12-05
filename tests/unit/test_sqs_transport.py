"""Use real botocore against faults rather than assuming its retry configuration."""

import asyncio
import time
from contextlib import closing
from datetime import UTC, datetime
from uuid import uuid7

import pytest
from botocore.exceptions import BotoCoreError, ClientError

from tests.support.fault_proxy import FaultServer
from url_shortener.contracts.events import ResolutionEvent
from url_shortener.contracts.queue import QueueSettings, sqs_client
from url_shortener.redirector.publisher import EventPublisher


@pytest.mark.parametrize("mode", ["hang", "reset", "unavailable"])
def test_sdk_has_one_bounded_attempt(mode):
    with FaultServer(mode) as server:
        settings = QueueSettings(
            queue_endpoint=server.endpoint, queue_url=server.endpoint + "/events"
        )
        with closing(sqs_client(settings)) as client:
            start = time.monotonic()
            with pytest.raises((BotoCoreError, ClientError)):
                client.get_queue_attributes(
                    QueueUrl=settings.queue_url, AttributeNames=["QueueArn"]
                )
            elapsed = time.monotonic() - start
        assert server.connections == 1
        assert elapsed < 2.3
        if mode == "hang":
            assert elapsed >= 1.8


def test_real_sdk_parses_partial_batch_response_and_stable_retry():
    def response(payload):
        entries = payload["Entries"]
        if len(entries) == 2:
            return 200, {
                "Successful": [{"Id": "0", "MessageId": "first", "MD5OfMessageBody": "x"}],
                "Failed": [{"Id": "1", "Code": "InternalError", "SenderFault": False}],
            }
        return 200, {"Successful": [{"Id": "1", "MessageId": "second", "MD5OfMessageBody": "x"}]}

    with FaultServer("script", responder=response) as server:
        settings = QueueSettings(
            queue_endpoint=server.endpoint, queue_url=server.endpoint + "/events"
        )
        publisher = EventPublisher(
            sqs_client(settings), settings.queue_url, start=False, sleep=lambda _: None
        )
        publisher._send([ResolutionEvent(uuid7(), uuid7(), datetime.now(UTC)) for _ in range(2)])
        assert [len(r["Entries"]) for r in server.requests] == [2, 1]
        assert server.requests[0]["Entries"][1] == server.requests[1]["Entries"][0]
        assert publisher.snapshot()["published"] == 2
        publisher.client.close()


def test_hung_publisher_drains_within_budget_and_reports_unsent_work():
    with FaultServer("hang") as server:
        settings = QueueSettings(
            queue_endpoint=server.endpoint, queue_url=server.endpoint + "/events"
        )
        publisher = EventPublisher(sqs_client(settings), settings.queue_url, flush_seconds=0.01)
        for _ in range(20):
            publisher.offer(uuid7())
        start = time.monotonic()
        asyncio.run(publisher.aclose(budget=4))
        assert time.monotonic() - start < 4.3
        counts = publisher.snapshot()
        assert counts["offered"] == sum(
            counts.get(key, 0)
            for key in (
                "published",
                "dropped_overflow",
                "dropped_send",
                "dropped_shutdown",
                "unknown_at_shutdown",
                "buffer_depth",
                "inflight",
            )
        )
