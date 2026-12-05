"""A shared atomic fixed-minute counter; HTTP policy belongs to the coordinator."""

import hashlib
import hmac
import math

from url_shortener.api.client_ip import bucket, client_ip
from url_shortener.storage.redis_guard import RedisUnavailable

INCREMENT_WINDOW = """
    local count = redis.call('INCR', KEYS[1])
    if count == 1 then redis.call('PEXPIRE', KEYS[1], ARGV[1]) end
    return count
"""


class RateLimitExceeded(Exception):
    def __init__(self, retry_after: int):
        super().__init__("creation rate reached")
        self.retry_after = retry_after


class CreationLimiter:
    def __init__(self, client, guard, metrics):
        self.client, self.guard, self.metrics = client, guard, metrics

    async def consume(self, owner_id, now, limit, *, scope="create"):
        minute = int(now.timestamp()) // 60
        key = f"rl:v1:{scope}:{owner_id}:{minute}"
        ttl = max(1, math.ceil(((minute + 1) * 60 - now.timestamp()) * 1000)) + 5000
        try:
            count = await self.guard.call(lambda: self.client.eval(INCREMENT_WINDOW, 1, key, ttl))
        except RedisUnavailable:
            self.metrics["limiter_unavailable"] += 1
            self.metrics[f"limiter_{scope}_unavailable"] += 1
            raise
        if count > limit:
            retry = max(1, math.ceil((minute + 1) * 60 - now.timestamp()))
            raise RateLimitExceeded(retry)


class IpLimiter(CreationLimiter):
    def __init__(self, client, guard, metrics, settings):
        super().__init__(client, guard, metrics)
        self.settings = settings

    async def consume_request(self, request, now, limit, *, scope):
        ip = client_ip(request.scope, self.settings.trusted_proxy_cidrs, self.metrics)
        subject = hmac.new(
            self.settings.ip_hash_key.get_secret_value().encode(),
            bucket(ip).encode(),
            hashlib.sha256,
        ).hexdigest()[:32]
        await self.consume(subject, now, limit, scope=scope)
