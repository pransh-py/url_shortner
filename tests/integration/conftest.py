"""Shared isolated PostgreSQL fixture; never migrate the development database."""

import secrets
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from url_shortener.config import Settings
from url_shortener.ops.roles import bootstrap_roles

ELASTICMQ_IMAGE = (
    "softwaremill/elasticmq-native:1.7.1@sha256:"
    "e4580ab9ad1bd5cd37b4ba04911bc5ccc8cd2d9ab4de56ece65acee71c24e05c"
)


@pytest.fixture(scope="session")
def queue_service():
    """Owned emulator with no persistent volume or real AWS credential chain."""
    from url_shortener.contracts.queue import QueueSettings, sqs_client

    name = f"urlshort-test-queue-{uuid4().hex}"
    try:
        subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--rm",
                "--name",
                name,
                "--label",
                "urlshort.test=1",
                "--memory",
                "192m",
                "-p",
                "127.0.0.1::9324",
                ELASTICMQ_IMAGE,
            ],
            check=True,
            capture_output=True,
        )
        port = int(
            subprocess.check_output(["docker", "port", name, "9324/tcp"], text=True)
            .strip()
            .rsplit(":", 1)[1]
        )
        endpoint = f"http://127.0.0.1:{port}"
        settings = QueueSettings(queue_endpoint=endpoint, queue_url=endpoint + "/queue/unused")
        client = sqs_client(settings)
        deadline = time.monotonic() + 30
        while True:
            try:
                client.list_queues()
                break
            except Exception:
                if time.monotonic() >= deadline:
                    raise RuntimeError("Owned queue startup timed out") from None
                time.sleep(0.1)
        yield {"name": name, "endpoint": endpoint, "client": client}
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)


@pytest.fixture
def event_queue(queue_service):
    import json

    client, endpoint = queue_service["client"], queue_service["endpoint"]
    token = uuid4().hex

    # ElasticMQ advertises its container URL by default; replace only the authority.
    def local_url(name):
        from urllib.parse import urlsplit

        advertised = client.create_queue(QueueName=name)["QueueUrl"]
        return endpoint + urlsplit(advertised).path

    dlq = local_url("dlq-" + token)
    arn = client.get_queue_attributes(QueueUrl=dlq, AttributeNames=["QueueArn"])["Attributes"][
        "QueueArn"
    ]
    source = local_url("events-" + token)
    client.set_queue_attributes(
        QueueUrl=source,
        Attributes={
            "VisibilityTimeout": "30",
            "ReceiveMessageWaitTimeSeconds": "20",
            "MessageRetentionPeriod": "345600",
            "RedrivePolicy": json.dumps({"deadLetterTargetArn": arn, "maxReceiveCount": 5}),
        },
    )
    client.set_queue_attributes(QueueUrl=dlq, Attributes={"MessageRetentionPeriod": "1209600"})
    try:
        yield {**queue_service, "url": source, "dlq": dlq}
    finally:
        client.delete_queue(QueueUrl=source)
        client.delete_queue(QueueUrl=dlq)


@dataclass
class OwnedPostgres:
    container: str
    host: str
    port: int
    owner_user: str
    management_user: str
    redirect_user: str
    worker_user: str
    passwords: dict[str, str] = field(repr=False)

    def connect(self, *, user="admin", database="postgres"):
        username = "postgres" if user == "admin" else getattr(self, f"{user}_user")
        return psycopg.connect(
            host=self.host,
            port=self.port,
            dbname=database,
            user=username,
            password=self.passwords[user],
            connect_timeout=2,
            autocommit=True,
        )


@pytest.fixture(scope="session")
def postgres_service(tmp_path_factory):
    """One owned tmpfs cluster per test run; shared Compose volumes are never mounted."""
    root = Path(__file__).resolve().parents[2]
    token = uuid4().hex
    name = f"urlshort-test-pg-{token}"
    passwords = {
        key: secrets.token_hex(32) for key in ("admin", "owner", "management", "redirect", "worker")
    }
    directory = tmp_path_factory.mktemp("postgres-service")
    env_file = directory / "postgres.env"
    env_file.write_text(f"POSTGRES_PASSWORD={passwords['admin']}\nPOSTGRES_DB=postgres\n")
    env_file.chmod(0o600)
    try:
        images = subprocess.check_output(
            ["docker", "compose", "config", "--images"], cwd=root, text=True
        ).splitlines()
        image = next(
            value for value in images if value.startswith("postgres:") and "@sha256:" in value
        )
        subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--rm",
                "--name",
                name,
                "--label",
                "urlshort.test=1",
                "--memory",
                "512m",
                "--cpus",
                "1",
                "--shm-size",
                "128m",
                "--tmpfs",
                "/var/lib/postgresql:rw,size=256m",
                "-p",
                "127.0.0.1::5432",
                "--env-file",
                str(env_file),
                image,
                "postgres",
                "-c",
                "max_connections=100",
                "-c",
                "log_min_error_statement=panic",
                "-c",
                "log_min_messages=log",
                "-c",
                "log_statement=none",
                "-c",
                "log_min_duration_statement=-1",
                "-c",
                "log_parameter_max_length=0",
                "-c",
                "log_parameter_max_length_on_error=0",
                "-c",
                "log_lock_waits=off",
                "-c",
                "log_error_verbosity=verbose",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        mapping = subprocess.check_output(["docker", "port", name, "5432/tcp"], text=True).strip()
        assert mapping.startswith("127.0.0.1:")
        service = OwnedPostgres(
            name,
            "127.0.0.1",
            int(mapping.rsplit(":", 1)[1]),
            f"urlshort_owner_{token}",
            f"urlshort_management_{token}",
            f"urlshort_redirect_{token}",
            f"urlshort_worker_{token}",
            passwords,
        )
        deadline = time.monotonic() + 30
        while True:
            try:
                admin = service.connect()
                break
            except psycopg.Error:
                if time.monotonic() >= deadline:
                    raise RuntimeError("Owned PostgreSQL startup timed out") from None
                time.sleep(0.05)
        with admin:
            admin.execute("SET log_statement = 'none'")
            admin.execute(
                sql.SQL(
                    "CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION "
                    "NOBYPASSRLS PASSWORD {}"
                ).format(sql.Identifier(service.owner_user), sql.Literal(passwords["owner"]))
            )
            # The observer must see other roles' active SQL to verify cancellation.
            admin.execute(
                sql.SQL("GRANT pg_read_all_stats TO {}").format(sql.Identifier(service.owner_user))
            )
            bootstrap_roles(
                admin,
                management_user=service.management_user,
                redirect_user=service.redirect_user,
                worker_user=service.worker_user,
                management_password=passwords["management"],
                redirect_password=passwords["redirect"],
                worker_password=passwords["worker"],
            )
        yield service
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)
        env_file.unlink(missing_ok=True)


@pytest.fixture
def app_db(postgres_service):
    service = postgres_service
    settings = Settings(
        _env_file=None,
        _secrets_dir=(),
        pg_host=service.host,
        pg_port=service.port,
        pg_user=service.owner_user,
        pg_password=service.passwords["owner"],
    )
    admin = service.connect()
    name = f"urlshort_test_{uuid4().hex}"
    assert name.startswith("urlshort_test_") and name != settings.pg_db
    connection, created = None, False
    try:
        try:
            admin.execute(
                sql.SQL("CREATE DATABASE {} OWNER {}").format(
                    sql.Identifier(name),
                    sql.Identifier(settings.pg_user),
                )
            )
            created = True
            connection = psycopg.connect(
                host=settings.pg_host,
                port=settings.pg_port,
                dbname=name,
                user=settings.pg_user,
                password=settings.pg_password.get_secret_value(),
                autocommit=True,
                connect_timeout=2,
            )
        except Exception as error:
            raise pytest.fail.Exception(
                f"test database setup failed ({type(error).__name__})", pytrace=False
            ) from None
        yield connection, settings.model_copy(update={"pg_db": name})
    finally:
        if connection is not None:
            connection.close()
        try:
            if created:
                admin.execute(
                    sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                        sql.Identifier(name),
                    )
                )
        finally:
            admin.close()


@pytest.fixture(scope="session")
def redis_services():
    """Own two disposable Redis containers; never touch the shared Compose stores."""
    import subprocess
    import time

    import redis

    root = Path(__file__).resolve().parents[2]
    containers = {}
    try:
        try:
            images = subprocess.check_output(
                ["docker", "compose", "config", "--images"],
                cwd=root,
                text=True,
                stderr=subprocess.DEVNULL,
            ).splitlines()
            image = next(
                value for value in images if value.startswith("redis:") and "@sha256:" in value
            )
            for service, config, memory in (
                ("cache", "cache.conf", "192m"),
                ("limits", "limits.conf", "64m"),
            ):
                name = f"urlshort-test-redis-{service}-{uuid4().hex}"
                containers[service] = {"name": name}
                subprocess.run(
                    [
                        "docker",
                        "run",
                        "-d",
                        "--rm",
                        "--name",
                        name,
                        "--label",
                        "urlshort.test=1",
                        "--memory",
                        memory,
                        "-p",
                        "127.0.0.1::6379",
                        "--mount",
                        f"type=bind,source={root / 'infra/compose/redis' / config},"
                        "target=/usr/local/etc/redis/redis.conf,readonly",
                        image,
                        "redis-server",
                        "/usr/local/etc/redis/redis.conf",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                mapping = subprocess.check_output(
                    ["docker", "port", name, "6379/tcp"], text=True
                ).strip()
                assert mapping.startswith("127.0.0.1:")
                port = int(mapping.rsplit(":", 1)[1])
                assert port not in (16379, 16380)
                containers[service]["port"] = port
                deadline = time.monotonic() + 10
                while True:
                    try:
                        with redis.Redis(host="127.0.0.1", port=port, socket_timeout=0.2) as client:
                            assert client.ping()
                        break
                    except redis.RedisError:
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(0.05)
        except Exception as error:
            raise pytest.fail.Exception(
                f"disposable Redis prerequisite failed ({type(error).__name__})", pytrace=False
            ) from None
        yield containers
    finally:
        for item in containers.values():
            subprocess.run(["docker", "unpause", item["name"]], capture_output=True)
            subprocess.run(["docker", "rm", "-f", item["name"]], capture_output=True)


@pytest.fixture
def redis_pair(redis_services):
    """Clear only this test session's disposable stores, giving each test fresh state."""
    import redis

    for item in redis_services.values():
        assert item["name"].startswith("urlshort-test-redis-")
        with redis.Redis(host="127.0.0.1", port=item["port"], socket_timeout=1) as client:
            client.flushdb()
    return redis_services


def runtime_settings(base, service, redis_pair, *, redirect_changes=None, **changes):
    from url_shortener.config import ManagementSettings
    from url_shortener.redirector.settings import RedirectSettings

    management = ManagementSettings(
        _env_file=None,
        _secrets_dir=(),
        **{
            **base.model_dump(),
            "ip_hash_key": "synthetic-private-test-ip-key-000000000000",
            "pg_user": service.management_user,
            "pg_password": service.passwords["management"],
            "redis_cache_port": redis_pair["cache"]["port"],
            "redis_limits_port": redis_pair["limits"]["port"],
            **changes,
        },
    )
    redirect_values = {
        key: value
        for key, value in management.model_dump().items()
        if key
        in {
            "short_origin",
            "pg_host",
            "pg_port",
            "pg_db",
            "redis_cache_host",
            "redis_cache_port",
            "redis_limits_host",
            "redis_limits_port",
            "ip_hash_key",
            "trusted_proxy_cidrs",
        }
    }
    redirect_values.update(pg_user=service.redirect_user, pg_password=service.passwords["redirect"])
    redirect_values.update(redirect_changes or {})
    redirect = RedirectSettings(_env_file=None, _secrets_dir=(), **redirect_values)
    return management, redirect


@pytest.fixture
def api_lab(app_db, redis_pair, postgres_service):
    """Drive separate management/redirect apps using actual scoped runtime logins."""
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from tests.support import service_apps
    from url_shortener.migrate import apply_migrations

    observer, base = app_db
    apply_migrations(observer)
    actors = {}
    for name, number, role in (("owner", 1, "user"), ("other", 2, "user"), ("admin", 3, "admin")):
        actors[name] = observer.execute(
            "INSERT INTO identity.users (provider, provider_user_id, role) "
            "VALUES ('local', %s, %s) RETURNING id",
            (number, role),
        ).fetchone()[0]
    defaults = {
        "local_fixture_auth": True,
        "local_fixture_key": "synthetic-local-fixture-key-for-isolated-tests",
    }
    config, _ = runtime_settings(base, postgres_service, redis_pair, **defaults)

    @asynccontextmanager
    async def opened(*, wait_for_pools=True, **changes):
        management, redirect = runtime_settings(
            base, postgres_service, redis_pair, **{**defaults, **changes}
        )
        async with service_apps.opened(management, redirect, wait_for_pools=wait_for_pools) as apps:
            async with service_apps.client(
                apps,
                headers={
                    "X-Local-Fixture-Key": management.local_fixture_key.get_secret_value(),
                    "X-Local-Fixture-User": "owner",
                    "Origin": management.app_origin,
                },
            ) as browser:
                yield apps, browser

    def run(work, **changes):
        async def scenario():
            async with opened(**changes) as (apps, browser):
                return await work(apps, browser)

        return asyncio.run(scenario())

    async def idle(apps):
        deadline = time.monotonic() + 2
        pools = [apps.management.state.pool, apps.redirect.state.redirect_pool]
        while True:
            stats = [pool.get_stats() for pool in pools]
            busy = observer.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                "AND pid <> pg_backend_pid() AND state IN ('active', 'idle in transaction')"
            ).fetchone()[0]
            if (
                all(
                    item.get("requests_waiting", 0) == 0
                    and item["pool_available"] == item["pool_size"]
                    for item in stats
                )
                and busy == 0
            ):
                break
            assert time.monotonic() < deadline, (stats, busy)
            await asyncio.sleep(0.01)
        for app in (apps.management, apps.redirect):
            assert all(value == 0 for value in getattr(app.state, "admission", {}).values())

    return SimpleNamespace(
        idle=idle,
        observer=observer,
        actors=actors,
        settings=config,
        redis=redis_pair,
        open=opened,
        run=run,
    )


@pytest.fixture
def session_lab(app_db, redis_pair, postgres_service):
    """Independent cookie jars with two actual apps and a scripted provider."""
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from tests.support import service_apps
    from tests.support.scripted_github import ScriptedGitHub
    from url_shortener.migrate import apply_migrations

    observer, base = app_db
    apply_migrations(observer)
    provider = ScriptedGitHub()
    defaults = {
        "app_origin": "https://app.localhost:8000",
        "short_origin": "https://s.localhost:8000",
        "github_client_id": "synthetic-client",
        "github_client_secret": "synthetic-oauth-secret",
        "github_allowed_ids": [101, 202],
        "github_admin_ids": [101],
        "sign_in_rate_per_minute": 1000,
    }
    settings, _ = runtime_settings(base, postgres_service, redis_pair, **defaults)

    @asynccontextmanager
    async def opened(**changes):
        management, redirect = runtime_settings(
            base, postgres_service, redis_pair, **{**defaults, **changes}
        )
        async with service_apps.opened(management, redirect, transport=provider.transport) as apps:
            async with service_apps.client(apps) as browser:
                yield apps, browser

    async def signin(browser, *, user_id=101, login="demo-owner"):
        started = await browser.get("/api/v1/auth/github/start")
        assert started.status_code == 302
        callback = provider.authorize(started.headers["location"], user_id=user_id, login=login)
        finished = await browser.get(callback)
        assert finished.status_code == 302
        assert finished.headers["location"] == "/"
        summary = await browser.get("/api/v1/session")
        assert summary.status_code == 200
        return summary.json()

    def headers(session):
        return {"Origin": settings.app_origin, "X-CSRF-Token": session["csrf_token"]}

    def run(work, **changes):
        async def scenario():
            async with opened(**changes) as (apps, browser):
                return await work(apps, browser)

        return asyncio.run(scenario())

    return SimpleNamespace(
        observer=observer,
        settings=settings,
        provider=provider,
        redis=redis_pair,
        open=opened,
        client=service_apps.client,
        signin=signin,
        headers=headers,
        run=run,
    )
