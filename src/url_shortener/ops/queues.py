"""Configure only this project's local emulator queues; preserve existing messages."""

import json
from contextlib import closing
from urllib.parse import urlsplit

from url_shortener.contracts.queue import sqs_client
from url_shortener.worker.queue_policy import UNVERIFIED_RETENTION, verify_queue_policy
from url_shortener.worker.settings import WorkerSettings


def ensure_queues(settings):
    expected = settings.queue_endpoint + "/000000000000/events"
    if settings.queue_url != expected:
        raise ValueError("This initializer is restricted to the default local events queue")
    with closing(sqs_client(settings)) as client:
        urls = {}
        for name in ("events-dlq", "events"):
            result = client.create_queue(QueueName=name)["QueueUrl"]
            # The emulator's advertised URL may use its container port. Never
            # follow an advertised authority; keep the configured loopback endpoint.
            urls[name] = settings.queue_endpoint + urlsplit(result).path
        arn = client.get_queue_attributes(QueueUrl=urls["events-dlq"], AttributeNames=["QueueArn"])[
            "Attributes"
        ]["QueueArn"]
        if settings.queue_retention_check == "required":
            client.set_queue_attributes(
                QueueUrl=urls["events-dlq"], Attributes={"MessageRetentionPeriod": "1209600"}
            )
        attributes = {
            "VisibilityTimeout": "30",
            "ReceiveMessageWaitTimeSeconds": "20",
            "RedrivePolicy": json.dumps({"deadLetterTargetArn": arn, "maxReceiveCount": 5}),
        }
        if settings.queue_retention_check == "required":
            attributes["MessageRetentionPeriod"] = "345600"
        client.set_queue_attributes(QueueUrl=urls["events"], Attributes=attributes)
        verified = verify_queue_policy(client, settings)
    return {"urls": urls, "retention_verified": verified}


def main():
    try:
        result = ensure_queues(WorkerSettings())
        print("OK local queues: visibility30s, poll20s, redrive5; messages preserved")
        print(
            "retention: VERIFIED source4days/DLQ14days in local emulator only"
            if result["retention_verified"]
            else UNVERIFIED_RETENTION
        )
        return 0
    except Exception as error:
        print(f"FAIL local queue configuration: {type(error).__name__}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
