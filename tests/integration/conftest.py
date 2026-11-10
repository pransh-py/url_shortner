"""Shared isolated PostgreSQL fixture; never migrate the development database."""

from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql

from url_shortener.config import load_settings


@pytest.fixture
def app_db():
    settings = load_settings()
    secret = Path(__file__).resolve().parents[2] / ".local/secrets/pg_superuser_password"
    try:
        admin_password = secret.read_text().strip()
    except OSError:
        raise pytest.fail.Exception(
            "integration prerequisite missing: run bootstrap and start Compose", pytrace=False
        ) from None
    try:
        admin = psycopg.connect(
            host=settings.pg_host,
            port=settings.pg_port,
            dbname="postgres",
            user="postgres",
            password=admin_password,
            autocommit=True,
            connect_timeout=2,
        )
    except Exception as error:
        raise pytest.fail.Exception(
            f"admin connection failed ({type(error).__name__})", pytrace=False
        ) from None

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


@pytest.fixture
def api_lab(app_db, redis_pair):
    """HTTP/SQL fixture in one disposable database and this session's own Redis."""
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    import httpx

    from url_shortener.api.app import create_app
    from url_shortener.config import Settings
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
    config = Settings(
        _env_file=None,
        _secrets_dir=None,
        **{
            **base.model_dump(),
            "redis_cache_port": redis_pair["cache"]["port"],
            "redis_limits_port": redis_pair["limits"]["port"],
            "local_fixture_auth": True,
            "local_fixture_key": "synthetic-local-fixture-key-for-isolated-tests",
        },
    )

    @asynccontextmanager
    async def opened(**changes):
        settings = Settings(_env_file=None, _secrets_dir=None, **{**config.model_dump(), **changes})
        app = create_app(settings)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 12345)),
                base_url=settings.app_origin,
                follow_redirects=False,
                headers={
                    "X-Local-Fixture-Key": config.local_fixture_key.get_secret_value(),
                    "X-Local-Fixture-User": "owner",
                    "Origin": settings.app_origin,
                },
            ) as client:
                yield app, client

    def run(work, **changes):
        async def scenario():
            async with opened(**changes) as (app, client):
                return await work(app, client)

        return asyncio.run(scenario())

    async def idle(app):
        import time

        deadline = time.monotonic() + 2
        while True:
            pools = [app.state.pool]
            if hasattr(app.state, "redirect_pool"):
                pools.append(app.state.redirect_pool)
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
        assert all(value == 0 for value in app.state.admission.values())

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
def session_lab(app_db, redis_pair):
    """Independent HTTPS cookie jars, a real DB, and a clearly scripted provider."""
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    import httpx

    from tests.support.scripted_github import ScriptedGitHub
    from url_shortener.api.app import create_app
    from url_shortener.config import Settings
    from url_shortener.migrate import apply_migrations

    observer, base = app_db
    apply_migrations(observer)
    provider = ScriptedGitHub()
    settings = Settings(
        _env_file=None,
        _secrets_dir=None,
        **{
            **base.model_dump(),
            "app_origin": "https://app.localhost:8000",
            "short_origin": "https://s.localhost:8000",
            "github_client_id": "synthetic-client",
            "github_client_secret": "synthetic-oauth-secret",
            "github_allowed_ids": [101, 202],
            "github_admin_ids": [101],
            "sign_in_rate_per_minute": 1000,
            "redis_cache_port": redis_pair["cache"]["port"],
            "redis_limits_port": redis_pair["limits"]["port"],
        },
    )

    def client(app):
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 12345)),
            base_url=settings.app_origin,
            follow_redirects=False,
        )

    @asynccontextmanager
    async def opened(**changes):
        configured = Settings(
            _env_file=None, _secrets_dir=None, **{**settings.model_dump(), **changes}
        )
        app = create_app(configured, github_transport=provider.transport)
        async with app.router.lifespan_context(app), client(app) as browser:
            yield app, browser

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
            async with opened(**changes) as (app, browser):
                return await work(app, browser)

        return asyncio.run(scenario())

    return SimpleNamespace(
        observer=observer,
        settings=settings,
        provider=provider,
        redis=redis_pair,
        open=opened,
        client=client,
        signin=signin,
        headers=headers,
        run=run,
    )
