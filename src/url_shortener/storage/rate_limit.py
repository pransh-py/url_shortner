"""A shared atomic fixed-minute counter; HTTP policy belongs to the coordinator."""

import math

from url_shortener.storage.redis_guard import RedisUnavailable

INCREMENT_WINDOW = """
    local count = redis.call('INCR', KEYS[1])
    if count == 1 then redis.call('PEXPIRE', KEYS[1], 120000) end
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
        try:
            count = await self.guard.call(lambda: self.client.eval(INCREMENT_WINDOW, 1, key))
        except RedisUnavailable:
            self.metrics["limiter_unavailable"] += 1
            raise
        if count > limit:
            retry = max(1, math.ceil((minute + 1) * 60 - now.timestamp()))
            raise RateLimitExceeded(retry)
