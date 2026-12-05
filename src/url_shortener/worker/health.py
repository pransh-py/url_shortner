"""Read-only dependency check; a stale/failed metrics file is checked by ops.alarms."""

from contextlib import closing

from url_shortener.contracts.queue import sqs_client
from url_shortener.worker.consumer import connect
from url_shortener.worker.queue_policy import UNVERIFIED_RETENTION, verify_queue_policy
from url_shortener.worker.settings import WorkerSettings


def main():
    try:
        settings = WorkerSettings()
        with connect(settings) as connection, closing(sqs_client(settings)) as client:
            connection.execute("SELECT 1")
            retention_verified = verify_queue_policy(client, settings)
        print("OK worker: database role, queue visibility/poll/redrive accepted")
        print(
            (
                "retention: VERIFIED from AWS queue attributes"
                if settings.environment == "production"
                else "retention: VERIFIED in local emulator only"
            )
            if retention_verified
            else UNVERIFIED_RETENTION
        )
        return 0
    except Exception as error:
        print(f"FAIL worker: {type(error).__name__}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
