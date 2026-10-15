"""A local diagnostic must report a refused connection without hidden retries."""

import socket
import time

from url_shortener.config import Settings
from url_shortener.doctor import _probe


def test_redis_refused_connection_is_reported_promptly(tmp_path):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]

    settings = Settings(
        _env_file=None,
        _secrets_dir=tmp_path,
        pg_password="synthetic-unused-password",
        redis_limits_port=port,
    )
    started = time.monotonic()
    result = _probe(settings, "redis-limits")
    elapsed = time.monotonic() - started

    assert result == {"ok": False, "detail": "ConnectionError"}
    assert elapsed < 1.5, f"Refused local connection took {elapsed:.2f}s"
