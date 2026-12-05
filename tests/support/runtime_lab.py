"""Owned real-process lab. Nothing here opens development volumes or credentials."""

import json
import os
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
from fastapi.responses import PlainTextResponse
from psycopg import sql

from tests.integration.conftest import ELASTICMQ_IMAGE
from tests.support.scripted_github import ScriptedGitHub
from url_shortener.api.app import create_management_app
from url_shortener.config import ManagementSettings
from url_shortener.contracts.queue import QueueSettings, sqs_client
from url_shortener.migrate import apply_migrations
from url_shortener.ops.roles import bootstrap_roles

ROOT = Path(__file__).resolve().parents[2]


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def create_management():
    """Scripted consent; actual PKCE, callback, DB sessions and secure cookies."""
    config = json.loads(Path(os.environ["URLSHORT_LAB_PROFILE"]).read_text())
    settings = ManagementSettings(_env_file=None, _secrets_dir=(), **config)
    provider = ScriptedGitHub()
    directory = Path(os.environ["URLSHORT_LAB_PROFILE"]).parent.parent

    async def controlled_provider(request):
        import asyncio

        control = directory / "ui-fault.json"
        options = json.loads(control.read_text()) if control.exists() else {}
        if request.url.path == "/login/oauth/access_token":
            await asyncio.sleep(float(options.get("delay_token_seconds", 0)))
        provider.mode = options.get("provider_mode", "ok")
        return await provider.handle(request)

    provider.transport = httpx.MockTransport(controlled_provider)
    app = create_management_app(settings, github_transport=provider.transport)
    original = app.state.github_provider.authorization_url

    async def scripted_consent(**kwargs):
        url = await original(**kwargs)
        return provider.authorize(url, user_id=101, login="demo-owner")

    app.state.github_provider.authorization_url = scripted_consent

    @app.get("/api/v1/lab-error")
    async def lab_error():
        raise RuntimeError("lab-redaction-canary-67")

    @app.get("/api/v1/lab-sql-error")
    async def lab_sql_error():
        async with app.state.pool.connection() as connection:
            await connection.execute("SELECT %s::integer", ("lab-redaction-canary-67",))

    app.add_middleware(
        StatisticsFaults, directory=Path(os.environ["URLSHORT_LAB_PROFILE"]).parent.parent
    )
    return app


class StatisticsFaults:
    """Test-only HTTP faults; never installed by the production factory."""

    def __init__(self, app, *, directory):
        self.app, self.directory = app, directory
        self.stats_requests = 0

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].endswith("/stats"):
            import asyncio
            from datetime import date
            from urllib.parse import parse_qs

            self.stats_requests += 1
            (self.directory / "ui-request-counts.json").write_text(
                json.dumps({"stats_requests": self.stats_requests})
            )
            control = self.directory / "ui-fault.json"
            options = json.loads(control.read_text()) if control.exists() else {}
            if options.get("mode") in {"plain503", "404"}:
                status = 503 if options["mode"] == "plain503" else 404
                return await PlainTextResponse("Lab HTTP fault", status_code=status)(
                    scope, receive, send
                )
            query = parse_qs(scope.get("query_string", b"").decode())
            if options.get("delay_days") and "from" in query and "to" in query:
                days = (
                    date.fromisoformat(query["to"][0]) - date.fromisoformat(query["from"][0])
                ).days
                if days == options["delay_days"]:
                    await asyncio.sleep(2)
        await self.app(scope, receive, send)


class RuntimeLab:
    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        self.identity = self.directory / "identity"
        self.identity.mkdir(parents=True, exist_ok=True)
        self.identity.chmod(0o700)
        self.token = uuid4().hex
        self.passwords = {
            name: secrets.token_hex(32)
            for name in ("admin", "owner", "management", "redirect", "worker")
        }
        self.containers, self.processes, self.streams = {}, {}, []
        self.ports = {
            name: free_port() for name in ("management", "redirect-1", "redirect-2", "edge")
        }
        self.app_origin = f"https://app-stage67.localhost:{self.ports['edge']}"
        self.short_origin = f"https://s-stage67.localhost:{self.ports['edge']}"
        self.environment = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("URLSHORT_", "AWS_"))
        }
        self.environment.update(
            PYTHONPATH=f"{ROOT / 'src'}:{ROOT}",
            AWS_EC2_METADATA_DISABLED="true",
            AWS_CONFIG_FILE=os.devnull,
            AWS_SHARED_CREDENTIALS_FILE=os.devnull,
        )

    def docker(self, *args):
        return subprocess.check_output(
            ["docker", *args], text=True, stderr=subprocess.STDOUT
        ).strip()

    def container(self, service, image, internal_port, *arguments):
        name = f"urlshort-stage67-{service}-{self.token}"
        self.containers[service] = name
        self.docker(
            "run",
            "-d",
            "--rm",
            "--name",
            name,
            "--label",
            f"urlshort.stage67={self.token}",
            "--memory",
            "512m" if service == "postgres" else "192m",
            "-p",
            f"127.0.0.1::{internal_port}",
            *arguments,
            image,
            *(
                ["redis-server", "/config.conf"]
                if service in {"cache", "limits"}
                else [
                    "postgres",
                    "-c",
                    "log_min_messages=log",
                    "-c",
                    "log_min_error_statement=panic",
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
                    "log_error_verbosity=terse",
                ]
                if service == "postgres"
                else []
            ),
        )
        return int(self.docker("port", name, f"{internal_port}/tcp").rsplit(":", 1)[1])

    def connect(self, role="owner"):
        user = (
            "postgres"
            if role == "admin"
            else "urlshort_owner_lab"
            if role == "owner"
            else f"urlshort_{role}_dev"
        )
        return psycopg.connect(
            host="127.0.0.1",
            port=self.ports["postgres"],
            dbname="postgres" if role == "admin" else "url_shortener_lab",
            user=user,
            password=self.passwords[role],
            autocommit=True,
            connect_timeout=2,
            options="-c statement_timeout=2000",
        )

    def setup(self):
        images = self.docker("compose", "config", "--images").splitlines()
        pg = next(image for image in images if image.startswith("postgres:"))
        redis_image = next(image for image in images if image.startswith("redis:"))
        env_file = self.identity / "postgres.env"
        env_file.write_text(f"POSTGRES_PASSWORD={self.passwords['admin']}\n")
        env_file.chmod(0o600)
        self.ports["postgres"] = self.container(
            "postgres",
            pg,
            5432,
            "--env-file",
            str(env_file),
            "--tmpfs",
            "/var/lib/postgresql:rw,size=256m",
        )
        for service in ("cache", "limits"):
            config = ROOT / "infra/compose/redis" / f"{service}.conf"
            self.ports[service] = self.container(
                service,
                redis_image,
                6379,
                "--mount",
                f"type=bind,source={config},target=/config.conf,readonly",
            )
        self.ports["queue"] = self.container("queue", ELASTICMQ_IMAGE, 9324)
        deadline = time.monotonic() + 30
        while True:
            try:
                with self.connect("admin") as admin:
                    admin.execute("SET log_statement='none'")
                    admin.execute("SET log_min_error_statement='panic'")
                    admin.execute(
                        sql.SQL("CREATE ROLE urlshort_owner_lab LOGIN PASSWORD {}").format(
                            sql.Literal(self.passwords["owner"])
                        )
                    )
                    bootstrap_roles(
                        admin,
                        **{
                            f"{name}_password": self.passwords[name]
                            for name in ("management", "redirect", "worker")
                        },
                    )
                    admin.execute("GRANT pg_read_all_stats TO urlshort_owner_lab")
                    admin.execute("CREATE DATABASE url_shortener_lab OWNER urlshort_owner_lab")
                break
            except psycopg.OperationalError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)
        with self.connect() as owner:
            apply_migrations(owner)
        endpoint = f"http://127.0.0.1:{self.ports['queue']}"
        self.queue_settings = QueueSettings(
            queue_endpoint=endpoint, queue_url=endpoint + "/queue/unused"
        )
        self.queue_client = sqs_client(self.queue_settings)
        while True:
            try:
                self.queue_client.list_queues()
                break
            except Exception:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)
        from urllib.parse import urlsplit

        self.dlq = (
            endpoint
            + urlsplit(self.queue_client.create_queue(QueueName="events-dlq")["QueueUrl"]).path
        )
        self.queue_url = (
            endpoint + urlsplit(self.queue_client.create_queue(QueueName="events")["QueueUrl"]).path
        )
        arn = self.queue_client.get_queue_attributes(
            QueueUrl=self.dlq, AttributeNames=["QueueArn"]
        )["Attributes"]["QueueArn"]
        self.queue_client.set_queue_attributes(
            QueueUrl=self.queue_url,
            Attributes={
                "VisibilityTimeout": "30",
                "ReceiveMessageWaitTimeSeconds": "20",
                "RedrivePolicy": json.dumps({"deadLetterTargetArn": arn, "maxReceiveCount": 5}),
            },
        )
        # Stable ElasticMQ1.7.1 does not implement retention; never claim it does.
        common = {"pg_port": self.ports["postgres"], "pg_db": "url_shortener_lab"}
        self.profiles = {
            "management": {
                **common,
                "ip_hash_key": secrets.token_hex(32),
                "pg_user": "urlshort_management_dev",
                "pg_password": self.passwords["management"],
                "app_origin": self.app_origin,
                "short_origin": self.short_origin,
                "redis_cache_port": self.ports["cache"],
                "redis_limits_port": self.ports["limits"],
                "github_client_id": "synthetic-client",
                "github_client_secret": "synthetic-oauth-secret",
                "github_allowed_ids": [101],
            },
            "redirect": {
                **common,
                "ip_hash_key": secrets.token_hex(32),
                "pg_user": "urlshort_redirect_dev",
                "pg_password": self.passwords["redirect"],
                "short_origin": self.short_origin,
                "redis_cache_port": self.ports["cache"],
                "redis_limits_port": self.ports["limits"],
                "queue_endpoint": endpoint,
                "queue_url": self.queue_url,
            },
            "worker": {
                **common,
                "pg_user": "urlshort_worker_dev",
                "pg_password": self.passwords["worker"],
                "queue_retention_check": "emulator_unsupported",
                "queue_endpoint": endpoint,
                "queue_url": self.queue_url,
                "metrics_path": str(self.directory / "worker-metrics.json"),
            },
        }
        self.save()
        subprocess.run(
            [
                "/opt/homebrew/bin/mkcert",
                "-cert-file",
                str(self.identity / "cert.pem"),
                "-key-file",
                str(self.identity / "key.pem"),
                "app-stage67.localhost",
                "s-stage67.localhost",
            ],
            check=True,
            capture_output=True,
        )
        self.ca = (
            Path(
                subprocess.check_output(["/opt/homebrew/bin/mkcert", "-CAROOT"], text=True).strip()
            )
            / "rootCA.pem"
        )
        for name in ("management", "redirect-1", "redirect-2", "worker"):
            self.start(name)
        config = (ROOT / "infra/caddy/Caddyfile.local").read_text()
        config = config.replace("http://:8000", f"https://:{self.ports['edge']}")
        for old, new in (
            ("app.localhost", "app-stage67.localhost"),
            ("s.localhost", "s-stage67.localhost"),
            (":8000", f":{self.ports['edge']}"),
            (":8101", f":{self.ports['management']}"),
            (":8201", f":{self.ports['redirect-1']}"),
            (":8202", f":{self.ports['redirect-2']}"),
        ):
            config = config.replace(old, new)
        config = config.replace(
            "\tbind 127.0.0.1",
            f"\tbind 127.0.0.1\n\ttls {self.identity / 'cert.pem'} {self.identity / 'key.pem'}",
        )
        path = self.directory / "Caddyfile"
        path.write_text(config)
        self.launch(
            "caddy",
            [str(ROOT / ".local/tools/caddy/caddy"), "run", "--config", str(path)],
            self.environment,
        )
        self.save()

    def launch(self, name, command, environment):
        log = (self.directory / f"{name}.log").open("a")
        self.streams.append(log)
        self.processes[name] = subprocess.Popen(
            command, cwd=self.directory, env=environment, stdout=log, stderr=subprocess.STDOUT
        )

    def start(self, name):
        service = "redirect" if name.startswith("redirect-") else name
        profile = self.identity / f"{service}.json"
        profile.write_text(json.dumps(self.profiles[service]))
        profile.chmod(0o600)
        environment = dict(self.environment)
        for key, value in self.profiles[service].items():
            environment[f"URLSHORT_{service.upper()}_{key.upper()}"] = (
                json.dumps(value) if isinstance(value, (list, dict)) else str(value)
            )
        if service == "worker":
            command = [sys.executable, "-m", "url_shortener.worker"]
        else:
            factory = (
                "tests.support.runtime_lab:create_management"
                if service == "management"
                else "url_shortener.redirector.app:create_redirect_app"
            )
            environment["URLSHORT_LAB_PROFILE"] = str(profile)
            command = [
                sys.executable,
                "-m",
                "uvicorn",
                "--factory",
                factory,
                "--host",
                "127.0.0.1",
                "--port",
                str(self.ports[name]),
                "--workers",
                "1",
                "--no-proxy-headers",
                "--no-access-log",
                "--log-level",
                "warning",
                "--timeout-graceful-shutdown",
                "10",
                "--limit-concurrency",
                "64" if service == "management" else "256",
            ]
        self.launch(name, command, environment)

    def save(self):
        (self.directory / "active-lab.json").write_text(
            json.dumps(
                {
                    "directory": str(self.directory),
                    "ports": self.ports,
                    "containers": self.containers,
                    "processes": {key: process.pid for key, process in self.processes.items()},
                    "app_origin": self.app_origin,
                    "short_origin": self.short_origin,
                },
                indent=2,
            )
        )

    def close(self):
        for name in list(self.containers.values()):
            subprocess.run(["docker", "unpause", name], capture_output=True)
        for process in self.processes.values():
            if process.poll() is None:
                process.terminate()
        deadline = time.monotonic() + 30
        for process in self.processes.values():
            try:
                process.wait(timeout=max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        for name in self.containers.values():
            subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)
        for stream in self.streams:
            stream.close()
