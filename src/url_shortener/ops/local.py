"""Run the Stage 5 loopback profile; Ctrl-C stops only this process's children."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from url_shortener.config import ManagementSettings
from url_shortener.redirector.settings import RedirectSettings


def child_environment(service: str) -> dict[str, str]:
    """Pass only this service's URLSHORT variables to its child process."""
    prefix = f"URLSHORT_{service.upper()}_"
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("URLSHORT_") or key.startswith(prefix)
    }


def main() -> int:
    root = Path.cwd()
    caddy = root / ".local/tools/caddy/caddy"
    config = root / "infra/caddy/Caddyfile.local"
    children = []
    try:
        management, redirect = ManagementSettings(), RedirectSettings()
        if (
            management.app_origin != "http://app.localhost:8000"
            or management.short_origin != "http://s.localhost:8000"
            or redirect.short_origin != management.short_origin
        ):
            raise ValueError("Local routing requires matching default HTTP origins")
        if not caddy.is_file() or not config.is_file():
            raise ValueError("Run scripts/install-caddy.sh from the project root first")
        subprocess.run([str(caddy), "validate", "--config", str(config)], check=True)
        for service, factory, port, cap in (
            ("management", "url_shortener.api.app:create_management_app", 8101, 64),
            ("redirect", "url_shortener.redirector.app:create_redirect_app", 8201, 256),
            ("redirect", "url_shortener.redirector.app:create_redirect_app", 8202, 256),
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
                        str(cap),
                    ],
                    env=child_environment(service),
                )
            )
        children.append(
            subprocess.Popen(
                [str(caddy), "run", "--config", str(config)],
                env={
                    key: value
                    for key, value in os.environ.items()
                    if not key.startswith("URLSHORT_")
                },
            )
        )
        print("Local HTTP routing on port 8000; management 8101; redirects 8201/8202.", flush=True)
        print(
            "Use service /readyz checks before use. This profile does not verify OAuth/TLS.",
            flush=True,
        )
        while all(child.poll() is None for child in children):
            time.sleep(0.25)
        raise RuntimeError("A local service exited")
    except KeyboardInterrupt:
        return 0
    except Exception as error:
        # Validation and subprocess exceptions may contain sensitive configuration.
        print(f"FAIL local profile: {type(error).__name__}", file=sys.stderr)
        return 1
    finally:
        for child in children:
            if child.poll() is None:
                child.send_signal(signal.SIGTERM)
        deadline = time.monotonic() + 10
        for child in children:
            try:
                child.wait(timeout=max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


if __name__ == "__main__":
    raise SystemExit(main())
