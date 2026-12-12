"""Distributed admission control: token buckets and in-flight counters.

The token bucket is a single atomic Lua script (one Redis round-trip), so a
1K-10K RPS fleet does not multiply Redis load per request. Two buckets are
checked together: the tenant bucket (shared by all of the tenant's users) and a
principal bucket (one credential cannot consume a whole tenant budget).

Failure policy when Redis is unavailable: *fail open with a local bound*. Each
API process falls back to in-process limits sized to ``limit / N``, where N is
``RATE_LIMIT_FALLBACK_PROCESSES`` (set it to the fleet's maximum process count).
A Redis outage then neither stops the platform nor lets one tenant exceed its
quota across the fleet; every degraded decision is counted in metrics.

In-flight requests are tracked as leases (a sorted set of request ids scored by
expiry), not a counter: a request that outlives its lease or a crashed process
can never leave the count wrong or negative.
"""
from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass
from typing import Any

import redis
import redis.asyncio as aioredis

from app.core.config import get_settings
from app.core.metrics import RATE_LIMIT_DEGRADED

from .cache import make_redis

TOKEN_BUCKET_LUA = """
local now = tonumber(ARGV[1])
local results = {}
local allowed = 1
local retry_after = 0
for i = 1, #KEYS do
  local rate = tonumber(ARGV[2 + (i - 1) * 2])
  local burst = tonumber(ARGV[3 + (i - 1) * 2])
  local state = redis.call('HMGET', KEYS[i], 'tokens', 'ts')
  local tokens = tonumber(state[1]) or burst
  local ts = tonumber(state[2]) or now
  tokens = math.min(burst, tokens + math.max(0, now - ts) * rate)
  results[i] = {tokens, ts}
  if tokens < 1 then
    allowed = 0
    retry_after = math.max(retry_after, (1 - tokens) / rate)
  end
end
for i = 1, #KEYS do
  local rate = tonumber(ARGV[2 + (i - 1) * 2])
  local burst = tonumber(ARGV[3 + (i - 1) * 2])
  local tokens = results[i][1]
  if allowed == 1 then tokens = tokens - 1 end
  redis.call('HSET', KEYS[i], 'tokens', tokens, 'ts', now)
  redis.call('EXPIRE', KEYS[i], math.ceil(burst / rate) + 2)
end
return {allowed, tostring(retry_after)}
"""

# KEYS[1] = tenant lease set; ARGV = request id, limit, now, lease expiry
INFLIGHT_ACQUIRE_LUA = """
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', ARGV[3])
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[2]) then return 0 end
redis.call('ZADD', KEYS[1], ARGV[4], ARGV[1])
redis.call('EXPIRE', KEYS[1], 3600)
return 1
"""

# One round trip per request: tenant + principal token buckets, then the tenant's
# in-flight lease set. A request refused for concurrency does not spend a token.
# It also refuses revoked tokens first (no tokens spent): KEYS[4] marks a revoked session,
# KEYS[5] holds the user's current token version after a bulk revocation.
# KEYS = tenant bucket, principal bucket, tenant lease set, revoked-session key, user-version key
#        (all share the tenant hash tag: cluster-safe)
# ARGV = now, tenant rate, tenant burst, principal rate, principal burst, lease id, in-flight limit, lease expiry,
#        token version (-1 = no revocation check)
ADMIT_LUA = """
if tonumber(ARGV[9]) >= 0 then
  if redis.call('EXISTS', KEYS[4]) == 1 then return {0, '0', 'revoked'} end
  local current = redis.call('GET', KEYS[5])
  if current and tonumber(current) ~= tonumber(ARGV[9]) then return {0, '0', 'revoked'} end
end
local now = tonumber(ARGV[1])
local state, tokens, retry_after = {}, {}, 0
for i = 1, 2 do
  local rate, burst = tonumber(ARGV[2 * i]), tonumber(ARGV[2 * i + 1])
  state[i] = redis.call('HMGET', KEYS[i], 'tokens', 'ts')
  local current = tonumber(state[i][1]) or burst
  local ts = tonumber(state[i][2]) or now
  tokens[i] = math.min(burst, current + math.max(0, now - ts) * rate)
  if tokens[i] < 1 then retry_after = math.max(retry_after, (1 - tokens[i]) / rate) end
end
local function save(spend)
  for i = 1, 2 do
    local rate, burst = tonumber(ARGV[2 * i]), tonumber(ARGV[2 * i + 1])
    redis.call('HSET', KEYS[i], 'tokens', tokens[i] - spend, 'ts', now)
    redis.call('EXPIRE', KEYS[i], math.ceil(burst / rate) + 2)
  end
end
if retry_after > 0 then save(0) return {0, tostring(retry_after), 'rate'} end
redis.call('ZREMRANGEBYSCORE', KEYS[3], '-inf', now)
if redis.call('ZCARD', KEYS[3]) >= tonumber(ARGV[7]) then save(0) return {0, '1', 'inflight'} end
save(1)
redis.call('ZADD', KEYS[3], ARGV[8], ARGV[6])
redis.call('EXPIRE', KEYS[3], 3600)
return {1, '0', 'ok'}
"""

# A lease outlives its request only if the process holding it dies; while the request
# runs, a per-process renewer extends it every INFLIGHT_RENEW_SECONDS. A crashed API
# process therefore stops counting against the tenant within INFLIGHT_LEASE_SECONDS,
# and a slow download keeps counting for as long as it actually runs.
INFLIGHT_LEASE_SECONDS = 90
INFLIGHT_RENEW_SECONDS = 30


def _keys(tenant_id: str, principal_id: str = "") -> tuple[str, str, str]:
    tag = "{" + tenant_id + "}"
    return f"tb:t:{tag}", f"tb:p:{tag}:{principal_id}", f"inflight:{tag}"


def _admit_keys(tenant_id: str, principal_id: str, session_id: str) -> list[str]:
    tag = "{" + tenant_id + "}"
    return [*_keys(tenant_id, principal_id), f"rv:s:{tag}:{session_id}", f"rv:u:{tag}:{principal_id}"]


@dataclass(frozen=True)
class Decision:
    allowed: bool
    retry_after_seconds: float = 0.0
    degraded: bool = False
    reason: str = "ok"  # "rate" or "inflight" when refused


class _LocalBucket:
    def __init__(self) -> None:
        self._state: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def take(self, key: str, rate: float, burst: float) -> Decision:
        now = time.monotonic()
        with self._lock:
            tokens, ts = self._state.get(key, (burst, now))
            tokens = min(burst, tokens + (now - ts) * rate)
            if tokens < 1:
                self._state[key] = (tokens, now)
                return Decision(False, (1 - tokens) / rate, degraded=True)
            self._state[key] = (tokens - 1, now)
            return Decision(True, degraded=True)


class _LocalCounter:
    """Per-process counters for degraded mode (in-flight requests, login attempts)."""

    def __init__(self) -> None:
        self._counts: dict[str, int] = {}
        self._windows: dict[str, tuple[int, float]] = {}
        self._lock = threading.Lock()

    def acquire(self, key: str, limit: int) -> bool:
        with self._lock:
            current = self._counts.get(key, 0)
            if current >= limit:
                return False
            self._counts[key] = current + 1
            return True

    def release(self, key: str) -> None:
        with self._lock:
            current = self._counts.get(key, 0)
            if current <= 1:
                self._counts.pop(key, None)
            else:
                self._counts[key] = current - 1

    def hit(self, key: str, limit: int, window_seconds: int) -> bool:
        now = time.monotonic()
        with self._lock:
            count, started = self._windows.get(key, (0, now))
            if now - started >= window_seconds:
                count, started = 0, now
            count += 1
            self._windows[key] = (count, started)
            if len(self._windows) > 50_000:  # bounded memory under a credential-stuffing burst
                self._windows = {k: v for k, v in self._windows.items() if now - v[1] < window_seconds}
            return count <= limit


class RateLimiter:
    def __init__(self, client: redis.Redis | None = None, redis_url: str | None = None) -> None:
        settings = get_settings()
        url = redis_url or settings.redis_url
        self.client = client or make_redis(url)
        self._bucket = self.client.register_script(TOKEN_BUCKET_LUA)
        self._acquire = self.client.register_script(INFLIGHT_ACQUIRE_LUA)
        self._admit = self.client.register_script(ADMIT_LUA)
        self._local = _LocalBucket()
        self._counter = _LocalCounter()
        self._share = max(1, settings.rate_limit_fallback_processes)
        # request id -> True when its lease lives in the local fallback, not Redis
        self._local_leases: set[str] = set()
        self._redis_url = url
        self._async: tuple[asyncio.AbstractEventLoop, Any, Any] | None = None
        # Redis-held leases of requests still running in this process: lease -> tenant.
        self._held: dict[str, str] = {}
        self._renewer: threading.Thread | None = None
        self._renewer_lock = threading.Lock()

    # --- lease renewal -------------------------------------------------
    def _track(self, tenant_id: str, lease: str) -> None:
        self._held[lease] = tenant_id
        if self._renewer is None:
            with self._renewer_lock:
                if self._renewer is None:
                    self._renewer = threading.Thread(target=self._renew_forever, name="inflight-lease-renewer",
                                                     daemon=True)
                    self._renewer.start()

    def _renew_forever(self) -> None:
        while True:
            time.sleep(INFLIGHT_RENEW_SECONDS)
            self.renew_leases()

    def renew_leases(self) -> int:
        """Extend every lease this process still holds (one pipelined round trip). Returns the count."""
        held = list(self._held.items())
        if not held:
            return 0
        expiry = time.time() + INFLIGHT_LEASE_SECONDS
        try:
            pipe = self.client.pipeline(transaction=False)
            for lease, tenant_id in held:
                pipe.zadd(_keys(tenant_id)[2], {lease: expiry}, xx=True)  # never resurrect a released lease
            pipe.execute()
        except redis.RedisError:
            return 0  # retried on the next tick; leases have 3 ticks of headroom
        return len(held)

    def _async_redis(self) -> tuple[Any, Any]:
        """Client bound to the running event loop (one per process in production)."""
        loop = asyncio.get_running_loop()
        if self._async is None or self._async[0] is not loop:
            settings = get_settings()
            client = aioredis.Redis.from_url(
                self._redis_url, decode_responses=True,
                socket_timeout=settings.redis_socket_timeout_seconds,
                socket_connect_timeout=settings.redis_socket_timeout_seconds,
                health_check_interval=30, max_connections=128,
            )
            self._async = (loop, client, client.register_script(ADMIT_LUA))
        return self._async[1], self._async[2]

    async def admit_async(self, tenant_id: str, principal_id: str, rate: int, burst: int, lease: str,
                          inflight_limit: int, session_id: str = "", token_version: int = -1) -> Decision:
        """`admit` on the event loop: the per-request hot path needs no worker-thread hop."""
        now = time.time()
        try:
            _, script = self._async_redis()
            allowed, retry_after, reason = await script(
                keys=_admit_keys(tenant_id, principal_id, session_id),
                args=[now, rate, burst, max(1, rate // 2), max(1, burst // 2), lease, inflight_limit,
                      now + INFLIGHT_LEASE_SECONDS, token_version],
            )
            if int(allowed):
                self._track(tenant_id, lease)
            return Decision(bool(int(allowed)), float(retry_after), reason=str(reason))
        except redis.RedisError:
            return self._admit_locally(tenant_id, rate, burst, lease, inflight_limit)

    async def release_inflight_async(self, tenant_id: str, request_id: str) -> None:
        if request_id in self._local_leases:
            self.release_inflight(tenant_id, request_id)  # local counter only: no I/O
            return
        self._held.pop(request_id, None)
        try:
            client, _ = self._async_redis()
            await client.zrem(_keys(tenant_id)[2], request_id)
        except redis.RedisError:
            pass  # the lease expires on its own

    def _admit_locally(self, tenant_id: str, rate: int, burst: int, lease: str, inflight_limit: int) -> Decision:
        """Degraded mode (Redis unreachable): this process's share of the tenant budget."""
        RATE_LIMIT_DEGRADED.labels("rate").inc()
        decision = self._local.take(f"t:{tenant_id}", max(1, rate / self._share), max(1, burst / self._share))
        if not decision.allowed:
            return Decision(False, decision.retry_after_seconds, degraded=True, reason="rate")
        RATE_LIMIT_DEGRADED.labels("inflight").inc()
        if not self._counter.acquire(f"inflight:{tenant_id}", max(1, inflight_limit // self._share)):
            return Decision(False, 1.0, degraded=True, reason="inflight")
        self._local_leases.add(lease)
        return Decision(True, degraded=True)

    def admit(self, tenant_id: str, principal_id: str, rate: int, burst: int, lease: str, inflight_limit: int,
              session_id: str = "", token_version: int = -1) -> Decision:
        """Rate check and in-flight lease in one Redis round trip (the per-request hot path)."""
        now = time.time()
        try:
            allowed, retry_after, reason = self._admit(
                keys=_admit_keys(tenant_id, principal_id, session_id),
                args=[now, rate, burst, max(1, rate // 2), max(1, burst // 2), lease, inflight_limit,
                      now + INFLIGHT_LEASE_SECONDS, token_version],
            )
            if int(allowed):
                self._track(tenant_id, lease)
            return Decision(bool(int(allowed)), float(retry_after), reason=reason.decode() if isinstance(reason, bytes) else reason)
        except redis.RedisError:
            return self._admit_locally(tenant_id, rate, burst, lease, inflight_limit)

    def check(self, tenant_id: str, principal_id: str, rate: int, burst: int) -> Decision:
        principal_rate = max(1, rate // 2)
        principal_burst = max(1, burst // 2)
        try:
            allowed, retry_after = self._bucket(
                keys=list(_keys(tenant_id, principal_id)[:2]),
                args=[time.time(), rate, burst, principal_rate, principal_burst],
            )
            return Decision(bool(int(allowed)), float(retry_after))
        except redis.RedisError:
            RATE_LIMIT_DEGRADED.labels("rate").inc()
            return self._local.take(f"t:{tenant_id}", max(1, rate / self._share), max(1, burst / self._share))

    def acquire_inflight(self, tenant_id: str, request_id: str, limit: int) -> bool:
        now = time.time()
        try:
            acquired = bool(self._acquire(keys=[_keys(tenant_id)[2]], args=[request_id, limit, now, now + INFLIGHT_LEASE_SECONDS]))
            if acquired:
                self._track(tenant_id, request_id)
            return acquired
        except redis.RedisError:
            RATE_LIMIT_DEGRADED.labels("inflight").inc()
            if not self._counter.acquire(f"inflight:{tenant_id}", max(1, limit // self._share)):
                return False
            self._local_leases.add(request_id)
            return True

    def release_inflight(self, tenant_id: str, request_id: str) -> None:
        if request_id in self._local_leases:
            self._local_leases.discard(request_id)
            self._counter.release(f"inflight:{tenant_id}")
            return
        self._held.pop(request_id, None)
        try:
            self.client.zrem(_keys(tenant_id)[2], request_id)
        except redis.RedisError:
            pass  # the lease expires on its own

    def check_login(self, key: str) -> bool:
        """Fixed-window login attempt limiter (per IP and per email)."""
        settings = get_settings()
        window = settings.login_window_seconds
        try:
            pipe = self.client.pipeline()
            pipe.incr(f"login:{key}")
            pipe.expire(f"login:{key}", window, nx=True)
            count, _ = pipe.execute()
            return int(count) <= settings.login_max_attempts_per_window
        except redis.RedisError:
            # Never fail open on authentication: fall back to a per-process window.
            RATE_LIMIT_DEGRADED.labels("login").inc()
            return self._counter.hit(f"login:{key}", settings.login_max_attempts_per_window, window)

    def record_violation(self, tenant_id: str) -> int:
        """Count admission rejections in a sliding minute for the enforcement policy."""
        settings = get_settings()
        bucket = int(time.time() // settings.enforcement_window_seconds)
        key = f"violations:{tenant_id}:{bucket}"
        try:
            pipe = self.client.pipeline()
            pipe.incr(key)
            pipe.expire(key, settings.enforcement_window_seconds * 2)
            count, _ = pipe.execute()
            return int(count)
        except redis.RedisError:
            return 0


_limiter: RateLimiter | None = None
_lock = threading.Lock()


def get_rate_limiter() -> RateLimiter:
    global _limiter
    with _lock:
        if _limiter is None:
            _limiter = RateLimiter()
        return _limiter
