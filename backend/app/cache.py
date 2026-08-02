"""Redis-backed cache, rate limiting, and conservative local fallback."""
import json
import threading
import time
from collections import defaultdict, deque
from typing import Any

import redis

from .config import get_settings
from .observability import CACHE_OPERATIONS


class CacheService:
    """Redis adapter that keeps reads available and rate limits conservatively."""

    def __init__(self) -> None:
        settings = get_settings()
        self.client = redis.Redis.from_url(settings.redis_url, decode_responses=True)
        self.default_ttl = settings.cache_ttl_seconds
        self._fallback_hits: dict[str, deque[float]] = defaultdict(deque)
        self._fallback_lock = threading.Lock()

    def get_json(self, key: str) -> Any | None:
        try:
            value = self.client.get(key)
            CACHE_OPERATIONS.labels("get", "hit" if value else "miss").inc()
            return json.loads(value) if value else None
        except redis.RedisError:
            CACHE_OPERATIONS.labels("get", "degraded").inc()
            return None

    def set_json(self, key: str, value: Any, ttl: int | None = None) -> None:
        try:
            self.client.setex(key, ttl or self.default_ttl, json.dumps(value, default=str))
            CACHE_OPERATIONS.labels("set", "success").inc()
        except redis.RedisError:
            CACHE_OPERATIONS.labels("set", "degraded").inc()
            return

    def delete(self, *keys: str) -> None:
        try:
            if keys:
                self.client.delete(*keys)
        except redis.RedisError:
            return

    def _allow_local(self, key: str, limit: int) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - 60
        with self._fallback_lock:
            hits = self._fallback_hits[key]
            while hits and hits[0] < cutoff:
                hits.popleft()
            if len(hits) >= limit:
                return False, len(hits)
            hits.append(now)
            return True, len(hits)

    def allow_request(
        self, tenant_id: str, user_id: str, limit: int | None = None
    ) -> tuple[bool, int]:
        """Enforce a shared tenant budget plus a principal budget.

        The tenant key prevents a noisy tenant from multiplying its allowance by
        creating many users. The principal key prevents one credential from
        consuming the entire tenant budget. Both use the same durable plan limit
        in the reference implementation; production plans may assign a lower
        principal share at the gateway.
        """
        settings = get_settings()
        effective_limit = limit or settings.request_rate_limit_per_minute
        tenant_key = f"rate:tenant:{tenant_id}"
        principal_key = f"rate:principal:{tenant_id}:{user_id}"
        try:
            pipe = self.client.pipeline(transaction=True)
            pipe.incr(tenant_key)
            pipe.expire(tenant_key, 60, nx=True)
            pipe.incr(principal_key)
            pipe.expire(principal_key, 60, nx=True)
            tenant_count, _, principal_count, _ = pipe.execute()
            current = max(int(tenant_count), int(principal_count))
            return (
                int(tenant_count) <= effective_limit
                and int(principal_count) <= effective_limit,
                current,
            )
        except redis.RedisError:
            tenant_allowed, tenant_count = self._allow_local(tenant_key, effective_limit)
            principal_allowed, principal_count = self._allow_local(
                principal_key, effective_limit
            )
            return tenant_allowed and principal_allowed, max(tenant_count, principal_count)

    def ping(self) -> bool:
        try:
            return bool(self.client.ping())
        except redis.RedisError:
            return False


cache = CacheService()
