"""Read-only local checks with hard process deadlines and redacted failures."""

import argparse
import asyncio
import json
import subprocess
import sys
from collections.abc import Sequence

import psycopg
import redis
from pydantic import ValidationError
from redis.backoff import NoBackoff
from redis.retry import Retry

from url_shortener.config import ManagementSettings, Settings, load_settings
from url_shortener.redirector.settings import RedirectSettings
from url_shortener.storage.permissions import validate_runtime_role

PROBES = ("postgres", "redis-cache", "redis-limits")


def _check_postgres(settings: Settings | RedirectSettings) -> str:
    if isinstance(settings, (ManagementSettings, RedirectSettings)):

        async def runtime_check():
            async with await psycopg.AsyncConnection.connect(
                host=settings.pg_host,
                port=settings.pg_port,
                dbname=settings.pg_db,
                user=settings.pg_user,
                password=settings.pg_password.get_secret_value(),
                connect_timeout=2,
                autocommit=True,
                options="-c statement_timeout=1000 -c lock_timeout=1000",
            ) as connection:
                service = "redirect" if isinstance(settings, RedirectSettings) else "management"
                await validate_runtime_role(connection, service=service)
                if service == "redirect":
                    await connection.execute("SELECT 1 FROM links.resolvable LIMIT 0")

        asyncio.run(runtime_check())
        return "runtime database permissions accepted"
    with psycopg.connect(
        host=settings.pg_host,
        port=settings.pg_port,
        dbname=settings.pg_db,
        user=settings.pg_user,
        password=settings.pg_password.get_secret_value(),
        connect_timeout=2,
        options="-c statement_timeout=1000 -c lock_timeout=1000",
        autocommit=True,
    ) as connection:
        row = connection.execute(
            "SELECT 1, current_setting('server_version'), current_user, rolsuper "
            "FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
    if row is None or row[0] != 1 or row[2] != settings.pg_user or row[3] is not False:
        raise ValueError("unexpected-database-or-superuser-role")
    return f"SELECT 1; PostgreSQL {row[1]}; application role is not a superuser"


def _check_redis(settings: Settings | RedirectSettings, name: str) -> str:
    cache = name == "redis-cache"
    host = settings.redis_cache_host if cache else settings.redis_limits_host
    port = settings.redis_cache_port if cache else settings.redis_limits_port
    expected_memory = 134217728 if cache else 33554432
    policy = "allkeys-lru" if cache else "noeviction"
    kind = "cache" if cache else "limits"
    username = getattr(settings, f"redis_{kind}_username", None)
    password = getattr(settings, f"redis_{kind}_password", None)
    with redis.Redis(
        host=host,
        port=port,
        username=username.get_secret_value() if username is not None else None,
        password=password.get_secret_value() if password is not None else None,
        lib_name=None,
        lib_version=None,
        decode_responses=True,
        socket_connect_timeout=1,
        socket_timeout=1,
        # redis-py retries connections by default; diagnostics report the first failure.
        retry=Retry(NoBackoff(), 0),
    ) as client:
        if not client.ping():
            raise ValueError("ping-failed")
        if settings.environment == "production":
            return "PONG; authenticated scoped account; memory policy requires an operator check"
        config = client.config_get("maxmemory", "maxmemory-policy", "appendonly", "save")
    if config != {
        "maxmemory": str(expected_memory),
        "maxmemory-policy": policy,
        "appendonly": "no",
        "save": "",
    }:
        raise ValueError("unexpected-redis-configuration")
    return f"PONG; {expected_memory // 1048576} MiB; {policy}; persistence off"


def _probe(settings: Settings | RedirectSettings, name: str) -> dict[str, str | bool]:
    try:
        detail = _check_postgres(settings) if name == "postgres" else _check_redis(settings, name)
    except Exception as error:
        # Client exceptions can contain credentials/DSNs: expose only their class.
        return {"ok": False, "detail": type(error).__name__}
    return {"ok": True, "detail": detail}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config-only", action="store_true", help="Validate settings only")
    parser.add_argument(
        "--service", choices=("operator", "management", "redirect", "worker"), default="operator"
    )
    parser.add_argument("--probe", choices=PROBES, help=argparse.SUPPRESS)
    arguments = parser.parse_args(argv)
    if arguments.service == "worker":
        from url_shortener.worker.health import main as worker_health
        from url_shortener.worker.settings import WorkerSettings

        if not arguments.config_only:
            return worker_health()
        try:
            WorkerSettings()
            print("OK worker configuration; passwords hidden")
            return 0
        except Exception as error:
            print(f"FAIL worker configuration: {type(error).__name__}")
            return 1
    try:
        settings = {
            "operator": load_settings,
            "management": ManagementSettings,
            "redirect": RedirectSettings,
        }[arguments.service]()
    except ValidationError as error:
        for item in error.errors(include_url=False, include_input=False, include_context=False):
            location = ".".join(str(part) for part in item["loc"])
            print(f"FAIL configuration: {location} ({item['type']})")
        return 1
    except Exception as error:
        print(f"FAIL configuration: {type(error).__name__}")
        return 1

    if arguments.probe:
        result = _probe(settings, arguments.probe)
        print(json.dumps(result))
        return 0 if result["ok"] else 1

    print(f"OK configuration: {settings.environment} settings loaded; passwords hidden")
    if arguments.config_only:
        return 0

    failed = False
    probes = PROBES
    for name in probes:
        try:
            # A child process also bounds a stalled driver/retry: no lingering threads.
            completed = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "url_shortener.doctor",
                    "--service",
                    arguments.service,
                    "--probe",
                    name,
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=4,
            )
            result = json.loads(completed.stdout)
            ok = completed.returncode == 0 and result.get("ok") is True
            detail = result["detail"]
        except subprocess.TimeoutExpired:
            ok, detail = False, "check exceeded its four-second deadline"
        except ValueError, KeyError:
            ok, detail = False, "check process failed (raw output withheld)"
        except OSError:
            ok, detail = False, "unable to start check process"
        print(f"{'OK' if ok else 'FAIL'} {name}: {detail}")
        failed |= not ok
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
