"""Verify advertised policy without treating missing emulator features as evidence."""

import json
import re
from urllib.parse import urlsplit

UNVERIFIED_RETENTION = "retention: UNVERIFIED (emulator does not expose MessageRetentionPeriod)"


def verify_queue_policy(client, settings) -> bool:
    attributes = client.get_queue_attributes(
        QueueUrl=settings.queue_url,
        AttributeNames=[
            "QueueArn",
            "VisibilityTimeout",
            "ReceiveMessageWaitTimeSeconds",
            "RedrivePolicy",
            "MessageRetentionPeriod",
        ],
    )["Attributes"]
    policy = json.loads(attributes["RedrivePolicy"])
    if (
        int(policy["maxReceiveCount"]) != 5
        or int(attributes["VisibilityTimeout"]) != 30
        or int(attributes["ReceiveMessageWaitTimeSeconds"]) != 20
    ):
        raise ValueError("Queue policy does not match the contract")
    target = policy["deadLetterTargetArn"].split(":")
    source = attributes["QueueArn"].split(":")
    if (
        len(target) != 6
        or len(source) != 6
        or target[:3] != ["arn", "aws", "sqs"]
        or source[:3] != ["arn", "aws", "sqs"]
        or target[3:5] != source[3:5]
        or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", target[5])
    ):
        raise ValueError("Unexpected dead-letter queue")
    if settings.environment == "production":
        account, name = urlsplit(settings.queue_url).path.strip("/").split("/")
        if source[3:] != [settings.queue_region, account, name] or target == source:
            raise ValueError("Queue ARN must match the configured account, region and name")
        dlq = f"https://sqs.{target[3]}.amazonaws.com/{target[4]}/{target[5]}"
    else:
        if target[4] != "000000000000":
            raise ValueError("Unexpected local dead-letter queue")
        dlq = settings.queue_endpoint + f"/{target[4]}/{target[5]}"
    target_attributes = client.get_queue_attributes(
        QueueUrl=dlq, AttributeNames=["MessageRetentionPeriod"]
    )["Attributes"]
    source_retention = attributes.get("MessageRetentionPeriod")
    dlq_retention = target_attributes.get("MessageRetentionPeriod")
    for actual, required in ((source_retention, 345600), (dlq_retention, 1209600)):
        if actual is None:
            if settings.queue_retention_check == "required":
                raise ValueError("Required retention attribute missing")
        elif int(actual) != required:
            raise ValueError("Unexpected queue retention")
    if settings.queue_retention_check == "required":
        if int(dlq_retention) >= (settings.raw_retention_days - 1) * 86400:
            raise ValueError("DLQ retention exceeds the deduplication window")
    return source_retention is not None and dlq_retention is not None
