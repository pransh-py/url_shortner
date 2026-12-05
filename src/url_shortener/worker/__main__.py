"""Run with python -m url_shortener.worker; no HTTP port or hidden AWS identity."""

import argparse

from pydantic import ValidationError

from url_shortener.worker.consumer import Consumer
from url_shortener.worker.settings import WorkerSettings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    try:
        settings = WorkerSettings()
        worker = Consumer(settings)
        worker.install_signals()
        worker.run(once=args.once)
        return 0
    except ValidationError:
        print("FAIL worker: invalid configuration (values withheld)")
    except Exception as error:
        print(f"FAIL worker: {type(error).__name__}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
