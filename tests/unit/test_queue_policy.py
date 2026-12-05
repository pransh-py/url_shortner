"""Missing emulator attributes never become a false retention guarantee."""

import json

import pytest

from url_shortener.worker.queue_policy import verify_queue_policy
from url_shortener.worker.settings import WorkerSettings


class Client:
    def __init__(self, retention):
        self.retention = retention

    def get_queue_attributes(self, *, QueueUrl, AttributeNames):
        if QueueUrl.endswith("events-dlq"):
            values = {"MessageRetentionPeriod": "1209600"} if self.retention is not None else {}
        else:
            values = {
                "QueueArn": "arn:aws:sqs:us-east-1:000000000000:events",
                "VisibilityTimeout": "30",
                "ReceiveMessageWaitTimeSeconds": "20",
                "RedrivePolicy": json.dumps(
                    {
                        "maxReceiveCount": 5,
                        "deadLetterTargetArn": "arn:aws:sqs:us-east-1:000000000000:events-dlq",
                    }
                ),
            }
            if self.retention is not None:
                values["MessageRetentionPeriod"] = self.retention
        return {"Attributes": values}


def settings(mode):
    return WorkerSettings(
        _env_file=None,
        _secrets_dir=(),
        pg_password="synthetic-test-only",
        queue_endpoint="http://127.0.0.1:19324",
        queue_url="http://127.0.0.1:19324/000000000000/events",
        queue_retention_check=mode,
    )


def test_required_mode_rejects_missing_retention():
    with pytest.raises(ValueError, match="Required retention"):
        verify_queue_policy(Client(None), settings("required"))


def test_explicit_unsupported_mode_marks_retention_unverified():
    assert verify_queue_policy(Client(None), settings("emulator_unsupported")) is False


@pytest.mark.parametrize("mode", ["required", "emulator_unsupported"])
def test_present_wrong_retention_fails_in_both_modes(mode):
    with pytest.raises(ValueError, match="Unexpected queue retention"):
        verify_queue_policy(Client("60"), settings(mode))
    assert verify_queue_policy(Client("345600"), settings(mode)) is True
