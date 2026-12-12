"""Two-tier read cache: per-process TTL cache in front of Redis.

* Redis (``REDIS_URL``) is a *cache* instance (LRU eviction allowed). The
  Celery broker uses a separate ``noeviction`` instance (``BROKER_URL``).
* Every Redis call has a sub-second socket timeout; on error the cache degrades
  to a miss instead of failing the request.
* Version-stamped keys (``tenant generation``) make invalidation O(1): bumping
  a tenant's generation orphans every cached list for that tenant.
* ``get_or_load`` collapses concurrent misses for one key inside a process
  (single-flight) to protect PostgreSQL from cache stampedes on hot keys.
"""
from __future__ import annotations

import json
import random
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any, cast

import redis

from app.core.config import get_settings
from app.core.metrics import CACHE_OPERATIONS


class LocalTTLCache:
    def __init__(self, max_entries: int = 10_000) -> None:
        self._data: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self._max = max_entries
        self._lock = threading.Lock()

    def get(self, key: str) -> Any | None:
        with self._lock:
            item = self._data.get(key)
            if item is None:
                return None
            expires, value = item
            if expires < time.monotonic():
                self._data.pop(key, None)
                return None
            self._data.move_to_end(key)
            return value

    def set(self, key: str, value: Any, ttl: float) -> None:
        with self._lock:
            self._data[key] = (time.monotonic() + ttl, value)
            self._data.move_to_end(key)
            while len(self._data) > self._max:
                self._data.popitem(last=False)

    def delete(self, *keys: str) -> None:
        with self._lock:
            for key in keys:
                self._data.pop(key, None)


def make_redis(url: str) -> redis.Redis:
    settings = get_settings()
    return redis.Redis.from_url(
        url,
        decode_responses=True,
        socket_timeout=settings.redis_socket_timeout_seconds,
        socket_connect_timeout=settings.redis_socket_timeout_seconds,
        health_check_interval=30,
        max_connections=128,
    )


class CacheService:
    def __init__(self, client: redis.Redis | None = None) -> None:
        settings = get_settings()
        self.client = client or make_redis(settings.redis_url)
        self.default_ttl = settings.cache_ttl_seconds
        self.local = LocalTTLCache()
        self.local_ttl = settings.local_cache_ttl_seconds
        self._inflight: dict[str, threading.Event] = {}
        self._inflight_lock = threading.Lock()

    # --- primitives ----------------------------------------------------
    def get_json(self, key: str, *, local: bool = False) -> Any | None:
        if local:
            value = self.local.get(key)
            if value is not None:
                CACHE_OPERATIONS.labels("local", "hit").inc()
                return value
        try:
            raw = self.client.get(key)
        except redis.RedisError:
            CACHE_OPERATIONS.labels("redis", "degraded").inc()
            return None
        CACHE_OPERATIONS.labels("redis", "hit" if raw else "miss").inc()
        if not raw:
            return None
        value = json.loads(cast(str | bytes, raw))
        if local:
            self.local.set(key, value, self.local_ttl)
        return value

    def set_json(self, key: str, value: Any, ttl: int | None = None, *, local: bool = False) -> None:
        # Jitter TTLs ±10% so keys written together do not expire together.
        effective = int((ttl or self.default_ttl) * random.uniform(0.9, 1.1)) or 1
        if local:
            self.local.set(key, value, min(self.local_ttl, effective))
        try:
            self.client.setex(key, effective, json.dumps(value, default=str))
        except redis.RedisError:
            CACHE_OPERATIONS.labels("redis", "degraded").inc()

    def delete(self, *keys: str) -> None:
        if not keys:
            return
        self.local.delete(*keys)
        try:
            self.client.delete(*keys)
        except redis.RedisError:
            CACHE_OPERATIONS.labels("redis", "degraded").inc()

    def get_or_load(
        self, key: str, loader: Callable[[], Any], ttl: int | None = None, *, local: bool = False
    ) -> Any:
        """Read-through with per-process single-flight on misses."""
        cached = self.get_json(key, local=local)
        if cached is not None:
            return cached
        with self._inflight_lock:
            waiter = self._inflight.get(key)
            leader = waiter is None
            if leader:
                waiter = threading.Event()
                self._inflight[key] = waiter
        assert waiter is not None
        if not leader:
            waiter.wait(timeout=2.0)
            cached = self.get_json(key, local=local)
            if cached is not None:
                return cached
            return loader()
        try:
            value = loader()
            if value is not None:
                self.set_json(key, value, ttl, local=local)
            return value
        finally:
            with self._inflight_lock:
                self._inflight.pop(key, None)
            waiter.set()

    # --- versioned namespaces -------------------------------------------
    def generation(self, namespace: str) -> int:
        try:
            value = cast(str | int | None, self.client.get(f"gen:{namespace}"))
            return int(value or 0)
        except redis.RedisError:
            return -1  # unknown generation → a key that is never written: always a miss

    def bump_generation(self, namespace: str) -> None:
        try:
            self.client.incr(f"gen:{namespace}")
        except redis.RedisError:
            CACHE_OPERATIONS.labels("redis", "degraded").inc()

    def ping(self) -> bool:
        try:
            return bool(self.client.ping())
        except redis.RedisError:
            return False


# --- key builders (one place, so invalidation cannot drift) ------------------
def asset_key(tenant_id: str, asset_id: str) -> str:
    return f"asset:{tenant_id}:{asset_id}"


def lineage_key(tenant_id: str, asset_id: str, direction: str, depth: int, generation: int) -> str:
    return f"lineage:{tenant_id}:g{generation}:{asset_id}:{direction}:{depth}"


def principal_key(user_id: str) -> str:
    return f"principal:{user_id}"


def search_key(tenant_id: str, generation: int, request_digest: str) -> str:
    return f"search:{tenant_id}:g{generation}:{request_digest}"


def statistics_key(tenant_id: str, generation: int) -> str:
    return f"stats:{tenant_id}:g{generation}"


_cache: CacheService | None = None
_cache_lock = threading.Lock()


def get_cache() -> CacheService:
    global _cache
    with _cache_lock:
        if _cache is None:
            _cache = CacheService()
        return _cache
