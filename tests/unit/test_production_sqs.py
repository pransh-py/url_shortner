"""AWS client construction is offline and cannot inherit developer credentials."""

import json
from contextlib import closing

import pytest
from botocore.credentials import Credentials
from botocore.stub import Stubber
from botocore.utils import InstanceMetadataFetcher

from tests.unit.test_production_settings import production
from url_shortener.contracts.queue import sqs_client
from url_shortener.worker.queue_policy import verify_queue_policy


def test_aws_factory_is_lazy_and_uses_the_regional_endpoint(monkeypatch):
    import socket

    def no_network(*args, **kwargs):
        pytest.fail("Client construction must not contact IMDS")

    monkeypatch.setattr(InstanceMetadataFetcher, "retrieve_iam_role_credentials", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)
    with closing(sqs_client(production("redirect"))) as client:
        assert client.meta.endpoint_url == "https://sqs.ap-south-1.amazonaws.com"
        assert client._request_signer._credentials.method == "iam-role"
        assert client.meta.config.retries["total_max_attempts"] == 1


def test_real_metadata_provider_has_no_v1_fallback(monkeypatch):
    from url_shortener.contracts.queue import instance_role_provider

    provider = instance_role_provider()
    fetcher = provider._role_fetcher
    assert fetcher._base_url == "http://169.254.169.254/"
    assert fetcher._imds_v1_disabled is True
    assert fetcher._session._proxy_config._proxies == {}
    monkeypatch.setattr(fetcher, "retrieve_iam_role_credentials", lambda: {})
    with pytest.raises(Exception, match="instance metadata"):
        provider.load().get_frozen_credentials()


@pytest.mark.parametrize(
    "target",
    [
        "arn:aws:sqs:ap-south-1:000000000001:events-dlq",
        "arn:aws:sqs:us-east-1:000000000001:events-dlq",
        "arn:aws:sqs:ap-south-1:000000000002:events-dlq",
    ],
)
def test_aws_queue_policy_checks_returned_arns_and_retention(target):
    settings = production("worker")
    with closing(sqs_client(settings)) as client:
        # Stubber prevents network access; signing would otherwise use deferred IMDS.
        client._request_signer._credentials = Credentials("synthetic", "synthetic")
        with Stubber(client) as stubber:
            stubber.add_response(
                "get_queue_attributes",
                {
                    "Attributes": {
                        "QueueArn": "arn:aws:sqs:ap-south-1:000000000001:events",
                        "VisibilityTimeout": "30",
                        "ReceiveMessageWaitTimeSeconds": "20",
                        "MessageRetentionPeriod": "345600",
                        "RedrivePolicy": json.dumps(
                            {"maxReceiveCount": 5, "deadLetterTargetArn": target}
                        ),
                    }
                },
                {
                    "QueueUrl": settings.queue_url,
                    "AttributeNames": [
                        "QueueArn",
                        "VisibilityTimeout",
                        "ReceiveMessageWaitTimeSeconds",
                        "RedrivePolicy",
                        "MessageRetentionPeriod",
                    ],
                },
            )
            if target == "arn:aws:sqs:ap-south-1:000000000001:events-dlq":
                stubber.add_response(
                    "get_queue_attributes",
                    {
                        "Attributes": {
                            "MessageRetentionPeriod": "1209600",
                        }
                    },
                    {
                        "QueueUrl": settings.queue_url + "-dlq",
                        "AttributeNames": ["MessageRetentionPeriod"],
                    },
                )
                assert verify_queue_policy(client, settings)
            else:
                with pytest.raises(ValueError):
                    verify_queue_policy(client, settings)
            stubber.assert_no_pending_responses()


@pytest.mark.parametrize(
    "name",
    [
        "AWS_ACCESS_KEY_ID",
        "AWS_ENDPOINT_URL_SQS",
        "AWS_CA_BUNDLE",
        "AWS_EC2_METADATA_SERVICE_ENDPOINT",
    ],
)
def test_aws_environment_overrides_fail_closed(monkeypatch, name):
    monkeypatch.setenv(name, "synthetic-untrusted-value")
    with pytest.raises(ValueError, match="values withheld") as error:
        sqs_client(production("redirect"))
    assert "synthetic-untrusted-value" not in str(error.value)


def test_instance_credentials_are_fetched_at_signing(monkeypatch):
    import io
    from datetime import UTC, datetime, timedelta

    from botocore.awsrequest import AWSResponse

    from url_shortener.contracts.queue import production_session

    calls = []

    def fetch(self):
        calls.append("fetch")
        return dict(
            access_key="synthetic-instance-access",
            secret_key="synthetic-instance-secret",
            token="synthetic-instance-token",
            expiry_time=(datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        )

    monkeypatch.setattr(InstanceMetadataFetcher, "retrieve_iam_role_credentials", fetch)
    session = production_session()
    assert [
        provider.METHOD for provider in session.get_component("credential_provider").providers
    ] == ["iam-role"]
    with closing(sqs_client(production("redirect"))) as client:
        assert not calls

        class Raw(io.BytesIO):
            def stream(self, amt=None, decode_content=False):
                yield self.read()

        def response(request, **kwargs):
            assert b"Credential=synthetic-instance-access/" in request.headers["Authorization"]
            assert request.url == "https://sqs.ap-south-1.amazonaws.com/"
            return AWSResponse(
                request.url,
                200,
                {"content-type": "application/x-amz-json-1.0"},
                Raw(b'{"Attributes":{}}'),
            )

        client.meta.events.register("before-send.sqs.GetQueueAttributes", response)
        client.get_queue_attributes(
            QueueUrl=production("redirect").queue_url, AttributeNames=["QueueArn"]
        )
        assert calls == ["fetch"]


def test_stalled_metadata_fetch_does_not_hold_redirect_requests(monkeypatch):
    import asyncio
    import threading
    import time
    from uuid import uuid4

    import httpx

    from url_shortener.domain.resolution import ResolvedLink
    from url_shortener.redirector.app import create_redirect_app
    from url_shortener.redirector.publisher import EventPublisher

    entered, release = threading.Event(), threading.Event()

    def stalled(self):
        entered.set()
        release.wait(5)
        return {}

    monkeypatch.setattr(InstanceMetadataFetcher, "retrieve_iam_role_credentials", stalled)

    async def scenario():
        settings = production("redirect")
        publisher = EventPublisher(sqs_client(settings), settings.queue_url, flush_seconds=0.01)
        app = create_redirect_app(settings)

        class Resolver:
            async def resolve(self, code):
                return ResolvedLink(uuid4(), code, "https://example.com/", "active", None, 1)

        app.state.resolver, app.state.publisher = Resolver(), publisher
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=settings.short_origin
            ) as client:
                assert (await client.get("/k7m2q9xa")).status_code == 302
                assert await asyncio.to_thread(entered.wait, 1)
                async with asyncio.timeout(0.5):
                    assert (await client.get("/k7m2q9xa")).status_code == 302
                assert not release.is_set()
            release.set()
            deadline = time.monotonic() + 2
            while not publisher.snapshot().get("dropped_send", 0):
                assert time.monotonic() < deadline
                await asyncio.sleep(0.01)
        finally:
            release.set()
            start = time.monotonic()
            await publisher.aclose(budget=0.5)
            assert time.monotonic() - start < 0.8

    asyncio.run(scenario())
