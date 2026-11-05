"""Verify the isolated stores use the same distinct policies as development."""

import pytest

from url_shortener.config import load_settings
from url_shortener.doctor import _check_redis

pytestmark = pytest.mark.integration


def test_disposable_redis_policies(redis_pair):
    settings = load_settings().model_copy(
        update={
            "redis_cache_port": redis_pair["cache"]["port"],
            "redis_limits_port": redis_pair["limits"]["port"],
        }
    )
    assert "128 MiB; allkeys-lru" in _check_redis(settings, "redis-cache")
    assert "32 MiB; noeviction" in _check_redis(settings, "redis-limits")
