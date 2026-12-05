"""Exercise real Redis ACLs in owned containers, with no development volumes."""

import secrets
import subprocess
import time
from contextlib import closing
from uuid import uuid4

import pytest
import redis

from url_shortener.ops.redis_acl import render_acl
from url_shortener.storage.rate_limit import INCREMENT_WINDOW

pytestmark = pytest.mark.integration
IMAGE = (
    "redis:8.2.10-alpine@sha256:b51665e66f00759be7c3152ad5ac3c66fb2f619c13ef62dea7cc1f9914524635"
)


@pytest.mark.parametrize("kind", ["cache", "limits"])
def test_scoped_redis_accounts(tmp_path, kind):
    passwords = {name: secrets.token_hex(32) for name in ("management", "redirect")}
    acl = tmp_path / "users.acl"
    acl.write_text(render_acl(kind, passwords))
    name = "urlshort-acl-" + uuid4().hex
    try:
        subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--rm",
                "--name",
                name,
                "--memory",
                "64m",
                "-p",
                "127.0.0.1::6379",
                "-v",
                f"{acl}:/users.acl:ro",
                IMAGE,
                "redis-server",
                "--aclfile",
                "/users.acl",
                "--save",
                "",
                "--appendonly",
                "no",
            ],
            check=True,
            capture_output=True,
        )
        port = int(
            subprocess.check_output(["docker", "port", name, "6379/tcp"], text=True)
            .strip()
            .rsplit(":", 1)[1]
        )
        clients = {
            user: redis.Redis(
                host="127.0.0.1",
                port=port,
                username=user,
                password=password,
                lib_name=None,
                lib_version=None,
                protocol=2,
                socket_timeout=1,
                socket_connect_timeout=1,
            )
            for user, password in passwords.items()
        }
        with closing(clients["management"]) as management, closing(clients["redirect"]) as redirect:
            deadline = time.monotonic() + 10
            while True:
                try:
                    assert redirect.ping()
                    break
                except redis.ConnectionError:
                    if time.monotonic() > deadline:
                        raise
                    time.sleep(0.05)
            for client in (management, redirect):
                for command in (("FLUSHALL",), ("CONFIG", "GET", "*"), ("KEYS", "*")):
                    with pytest.raises(redis.ResponseError):
                        client.execute_command(*command)
            if kind == "cache":
                assert redirect.set("link:v1:k7m2q9xa", "synthetic", px=60000)
                assert redirect.get("link:v1:k7m2q9xa") == b"synthetic"
                assert management.delete("link:v1:k7m2q9xa") == 1
                with pytest.raises(redis.ResponseError):
                    management.get("link:v1:k7m2q9xa")
                with pytest.raises(redis.ResponseError):
                    redirect.delete("link:v1:k7m2q9xa")
                with pytest.raises(redis.ResponseError):
                    redirect.get("unrelated:key")
            else:
                for client in (management, redirect):
                    assert client.eval(INCREMENT_WINDOW, 1, "rl:v1:synthetic", 1000) >= 1
                    with pytest.raises(redis.ResponseError):
                        client.eval(INCREMENT_WINDOW, 1, "unrelated:key", 1000)
            with closing(redis.Redis(host="127.0.0.1", port=port)) as anonymous:
                with pytest.raises(redis.AuthenticationError):
                    anonymous.ping()
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
