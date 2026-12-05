"""Run one bounded analytics-retention batch using the worker role."""

from url_shortener.worker.consumer import connect
from url_shortener.worker.settings import WorkerSettings
from url_shortener.worker.store import cleanup_batch


def main():
    try:
        settings = WorkerSettings()
        with connect(settings) as connection:
            import time

            connection.statement_cap = settings.cleanup_client_timeout
            with connection.deadline(time.monotonic() + settings.cleanup_client_timeout):
                result = cleanup_batch(connection, settings)
        print(
            f"OK analytics cleanup: raw={result['click_events']} "
            f"daily={result['daily_link_clicks']}"
        )
        return 0
    except Exception as error:
        print(f"FAIL analytics cleanup: {type(error).__name__}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
