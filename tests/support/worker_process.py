"""Explicit disposable worker configuration for subprocess fault drills."""

import json
import os


def environment(settings):
    result = {
        key: value for key, value in os.environ.items() if not key.startswith(("URLSHORT_", "AWS_"))
    }
    result.update(
        AWS_EC2_METADATA_DISABLED="true",
        AWS_CONFIG_FILE=os.devnull,
        AWS_SHARED_CREDENTIALS_FILE=os.devnull,
    )
    for key, value in settings.model_dump().items():
        if value is None:
            continue
        if hasattr(value, "get_secret_value"):
            value = value.get_secret_value()
        result["URLSHORT_WORKER_" + key.upper()] = (
            json.dumps(value) if isinstance(value, (list, dict)) else str(value)
        )
    return result
