"""Run the native local services plus worker; Ctrl-C stops only these children."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from url_shortener.config import ManagementSettings
from url_shortener.ops.queues import ensure_queues
from url_shortener.redirector.settings import RedirectSettings
from url_shortener.worker.settings import WorkerSettings


def child_environment(service: str) -> dict[str, str]:
    """Pass only this service's URLSHORT variables to its child process."""
    prefix = f"URLSHORT_{service.upper()}_"
    values = {
        key: value
        for key, value in os.environ.items()
        if (not key.startswith("URLSHORT_") or key.startswith(prefix))
        and not key.startswith("AWS_")
    }
    values.update(
        AWS_CONFIG_FILE=os.devnull,
        AWS_SHARED_CREDENTIALS_FILE=os.devnull,
        AWS_EC2_METADATA_DISABLED="true",
    )
    return values


def main() -> int:
    root = Path.cwd()
    caddy = root / ".local/tools/caddy/caddy"
    config = root / "infra/caddy/Caddyfile.local"
    children = []
    stopping = False

    def request_stop(signum, frame):
        nonlocal stopping
        stopping = True

    previous_handlers = {
        signum: signal.signal(signum, request_stop) for signum in (signal.SIGINT, signal.SIGTERM)
    }
    try:
        management, redirect, worker = ManagementSettings(), RedirectSettings(), WorkerSettings()
        if (
            worker.queue_endpoint != redirect.queue_endpoint
            or worker.queue_url != redirect.queue_url
            or not worker.queue_endpoint
        ):
            raise ValueError("Configure matching local queue endpoints for redirect and worker")
        if (
            management.app_origin != "http://app.localhost:8000"
            or management.short_origin != "http://s.localhost:8000"
            or redirect.short_origin != management.short_origin
        ):
            raise ValueError("Local routing requires matching default HTTP origins")
        if not caddy.is_file() or not config.is_file():
            raise ValueError("Run scripts/install-caddy.sh from the project root first")
        subprocess.run([str(caddy), "validate", "--config", str(config)], check=True)
        try:
            ensure_queues(worker)
        except Exception as error:
            # Queue failure must not gate HTTP startup. On a broker recreation,
            # rerun ops.queues to restore queue policy; worker.health checks the policy.
            print(f"Local queue initialization deferred: {type(error).__name__}", flush=True)
        for service, factory, port in (
            ("management", "url_shortener.api.app:create_management_app", 8101),
            ("redirect", "url_shortener.redirector.app:create_redirect_app", 8201),
            ("redirect", "url_shortener.redirector.app:create_redirect_app", 8202),
        ):
            children.append(
                subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "uvicorn",
                        "--factory",
                        factory,
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(port),
                        "--workers",
                        "1",
                        "--no-proxy-headers",
                        "--no-access-log",
                        "--log-level",
                        "warning",
                        "--limit-concurrency",
                        str(
                            management.uvicorn_concurrency
                            if service == "management"
                            else redirect.uvicorn_concurrency
                        ),
                        "--timeout-graceful-shutdown",
                        str(
                            management.uvicorn_graceful_seconds
                            if service == "management"
                            else redirect.uvicorn_graceful_seconds
                        ),
                    ],
                    env=child_environment(service),
                )
            )
        children.append(
            subprocess.Popen(
                [sys.executable, "-m", "url_shortener.worker"], env=child_environment("worker")
            )
        )
        children.append(
            subprocess.Popen(
                [str(caddy), "run", "--config", str(config)],
                env={
                    key: value
                    for key, value in os.environ.items()
                    if not key.startswith(("URLSHORT_", "AWS_"))
                },
            )
        )
        print("Local HTTP routing on port 8000; management 8101; redirects 8201/8202.", flush=True)
        print(
            "Use service /readyz checks before use. This profile does not verify OAuth/TLS.",
            flush=True,
        )
        while not stopping and all(child.poll() is None for child in children):
            time.sleep(0.25)
        if stopping:
            # Uvicorn re-raises SIGTERM after lifespan shutdown: -15 is expected
            # for children we stop, but an unsolicited child exit is a failure.
            return 0
        raise RuntimeError("A local service exited")
    except KeyboardInterrupt:
        return 0
    except Exception as error:
        # Validation and subprocess exceptions may contain sensitive configuration.
        print(f"FAIL local profile: {type(error).__name__}", file=sys.stderr)
        return 1
    finally:
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
        for child in children:
            if child.poll() is None:
                child.send_signal(signal.SIGTERM)
        deadline = time.monotonic() + 30
        for child in children:
            try:
                child.wait(timeout=max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


if __name__ == "__main__":
    raise SystemExit(main())
