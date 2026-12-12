"""Correctness under concurrency and dependency failure (real PostgreSQL, Redis and MinIO).

Each test pins one invariant that happy-path tests cannot see:
duplicate deliveries, racing completions, leases that outlive a crash, and
admission control while Redis is unreachable.
"""
from __future__ import annotations

import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from sqlalchemy import func, select


def _execution(tenant_id: str) -> str:
    from app.db.session import SessionLocal
    from app.models import JobStatus, PipelineExecution

    with SessionLocal() as db:
        row = PipelineExecution(tenant_id=tenant_id, name="t", status=JobStatus.QUEUED.value, parameters={})
        db.add(row)
        db.commit()
        return row.id


def test_duplicate_delivery_never_releases_the_running_workers_slot(admin) -> None:
    """Worker A runs X; a duplicate delivery of X must not free A's tenant slot."""
    from app.processing.tracking import execution_lock
    from app.workers import tasks

    running = _execution(admin.tenant_id)
    with execution_lock(running) as owned:  # worker A holds the execution
        assert owned
        assert tasks.acquire_slot(admin.tenant_id, running, limit=1)
        tasks.process_media_pipeline(running)  # worker B: duplicate delivery returns early
        other = _execution(admin.tenant_id)
        assert not tasks.acquire_slot(admin.tenant_id, other, limit=1), "slot of a running job was released"
        tasks.release_slot(admin.tenant_id, running)


def test_slot_lease_survives_long_jobs_and_expires_after_a_crash(admin, monkeypatch) -> None:
    from app.workers import tasks

    monkeypatch.setattr(tasks, "SLOT_LEASE_SECONDS", 0.6)
    long_job, crashed, newcomer = (str(uuid.uuid4()) for _ in range(3))

    assert tasks.acquire_slot(admin.tenant_id, long_job, limit=1)
    with tasks._renewing(admin.tenant_id, long_job):  # renewed every 0.2 s
        time.sleep(1.5)  # well past the original lease
        assert not tasks.acquire_slot(admin.tenant_id, newcomer, limit=1)
    tasks.release_slot(admin.tenant_id, long_job)

    assert tasks.acquire_slot(admin.tenant_id, crashed, limit=1)  # never renewed, never released
    time.sleep(0.8)
    assert tasks.acquire_slot(admin.tenant_id, newcomer, limit=1), "a crashed worker's lease must expire"


def test_concurrent_completion_finalizes_exactly_once(admin) -> None:
    from app.db.session import SessionLocal
    from app.models import AuditEvent, OutboxEvent
    from app.schemas import UploadComplete
    from app.services import auth, uploads

    created = admin.client.post("/api/v1/uploads", headers=admin.headers, json={
        "filename": "race.bin", "media_type": "application/octet-stream", "asset_type": "raw_file",
        "size_bytes": 4096, "processing_profile": "upload_only"}).json()
    assert httpx.put(created["parts"][0]["url"], content=b"r" * 4096).status_code == 200

    def complete(_: int) -> str:
        with SessionLocal() as db:
            principal = auth.resolve_principal(db, admin.token)
            try:
                return uploads.complete_upload(db, principal, created["upload_id"], UploadComplete()).asset.status
            except Exception as exc:  # a loser may see "finalizing, retry shortly"
                return getattr(exc, "code", type(exc).__name__)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(complete, range(8)))
    assert "available" in results
    assert set(results) <= {"available", "upload_finalizing"}, results
    with SessionLocal() as db:
        published = db.scalar(select(func.count()).select_from(OutboxEvent).where(OutboxEvent.event_type == "asset.available"))
        completed = db.scalar(select(func.count()).select_from(AuditEvent).where(AuditEvent.action == "upload.complete"))
    assert published == 1 and completed == 1
    usage = admin.client.get("/api/v1/tenant/usage", headers=admin.headers).json()
    assert usage["storage_bytes"] == 4096


def test_inflight_leases_cannot_go_negative(admin) -> None:
    from app.infra.ratelimit import get_rate_limiter

    limiter = get_rate_limiter()
    assert limiter.acquire_inflight(admin.tenant_id, "r1", 1)
    assert not limiter.acquire_inflight(admin.tenant_id, "r2", 1)
    limiter.release_inflight(admin.tenant_id, "r1")
    limiter.release_inflight(admin.tenant_id, "r1")  # double release is harmless
    assert limiter.acquire_inflight(admin.tenant_id, "r2", 1)
    assert not limiter.acquire_inflight(admin.tenant_id, "r3", 1)


def test_admission_stays_bounded_while_redis_is_down(clean_state, monkeypatch) -> None:
    from app.core.config import get_settings
    from app.infra.ratelimit import RateLimiter

    settings = get_settings()
    monkeypatch.setattr(settings, "rate_limit_fallback_processes", 2)
    limiter = RateLimiter(redis_url="redis://127.0.0.1:1/0")  # nothing listens there

    attempts = [limiter.check_login("ip:203.0.113.9") for _ in range(settings.login_max_attempts_per_window + 3)]
    assert attempts.count(False) == 3, "login throttling must not fail open"

    assert limiter.acquire_inflight("t", "a", 4) and limiter.acquire_inflight("t", "b", 4)
    assert not limiter.acquire_inflight("t", "c", 4)  # 4 / 2 processes = 2 per process
    limiter.release_inflight("t", "a")
    assert limiter.acquire_inflight("t", "c", 4)


def test_closure_expansion_guard_applies_to_postgresql(admin, monkeypatch) -> None:
    from app.services import lineage

    a, b, c, d = (admin.register(f"{n}.bin")["id"] for n in "abcd")
    admin.link([a], [b])
    admin.link([b], [c])
    monkeypatch.setattr(lineage, "MAX_CLOSURE_PAIRS_PER_WRITE", 2)  # c has 3 ancestors incl. itself
    response = admin.link([c], [d], expect=409)
    assert response["code"] == "lineage_too_large"


@pytest.mark.parametrize("threads", [6])
def test_concurrent_cycle_forming_writes_admit_at_most_one(admin, threads: int) -> None:
    """x→y and y→x submitted together: the tenant lineage lock lets only one win."""
    x, y = admin.register("x.bin")["id"], admin.register("y.bin")["id"]
    barrier = threading.Barrier(threads)

    def link(index: int) -> int:
        pair = ([x], [y]) if index % 2 else ([y], [x])
        barrier.wait()
        return admin.client.post("/api/v1/transformations", headers=admin.headers, json={
            "type": "derive",
            "inputs": [{"asset_id": i} for i in pair[0]],
            "outputs": [{"asset_id": o, "role": "output"} for o in pair[1]]}).status_code

    with ThreadPoolExecutor(max_workers=threads) as pool:
        codes = list(pool.map(link, range(threads)))
    directions = admin.client.get(f"/api/v1/assets/{x}/descendants", headers=admin.headers).json()["items"]
    reverse = admin.client.get(f"/api/v1/assets/{y}/descendants", headers=admin.headers).json()["items"]
    assert not (directions and reverse), f"cycle committed: {codes}"


def test_database_guards_apply_without_startup_options(migrated_database) -> None:
    """Behind PgBouncer no startup options arrive: the database defaults must still bound every session."""
    import psycopg

    from app.core.config import get_settings

    url = get_settings().database_url.replace("postgresql+psycopg://", "postgresql://")
    with psycopg.connect(url) as connection:  # no options, like a pooled connection
        values = {name: connection.execute(f"SHOW {name}").fetchone()[0]
                  for name in ("statement_timeout", "lock_timeout", "idle_in_transaction_session_timeout")}
    assert values == {"statement_timeout": "5s", "lock_timeout": "3s", "idle_in_transaction_session_timeout": "30s"}


def test_session_locks_are_refused_behind_a_transaction_pooler(monkeypatch) -> None:
    from app.core.config import get_settings
    from app.processing.tracking import execution_lock

    monkeypatch.setattr(get_settings(), "db_transaction_pooler", True)
    with pytest.raises(RuntimeError, match="direct PostgreSQL connection"):
        with execution_lock("x"):
            pass


def test_search_results_are_cached_and_invalidated_by_any_asset_commit(admin, monkeypatch) -> None:
    from app.infra.search import get_search

    service = get_search()
    calls = {"n": 0}
    original = service._search_uncached

    def counting(*args, **kwargs):
        calls["n"] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(service, "_search_uncached", counting)
    search = lambda: admin.client.post("/api/v1/assets/search", headers=admin.headers, json={"query": "cachedoc"}).json()  # noqa: E731
    asset = admin.register("cachedoc-1.bin")
    assert [i["id"] for i in search()["items"]] == [asset["id"]]
    search()
    assert calls["n"] == 1, "identical search within the generation must be served from cache"

    # a write path that never calls the cache helpers (registration) still invalidates through the commit hook
    second = admin.register("cachedoc-2.bin")
    assert {i["id"] for i in search()["items"]} == {asset["id"], second["id"]}
    assert calls["n"] == 2

    admin.client.patch(f"/api/v1/assets/{asset['id']}", headers=admin.headers, json={"metadata": {"k": "v"}})
    updated = {i["id"]: i for i in search()["items"]}
    assert updated[asset["id"]]["metadata"] == {"k": "v"}


def test_admission_is_one_round_trip_and_inflight_refusal_keeps_rate_tokens(clean_state) -> None:
    from app.infra.ratelimit import get_rate_limiter

    limiter = get_rate_limiter()
    # tenant burst 4 -> this principal may burst 2; refill (1/s) is negligible within the test
    assert limiter.admit("t1", "p", 1, 4, "a", 1).allowed
    refused = limiter.admit("t1", "p", 1, 4, "b", 1)
    assert not refused.allowed and refused.reason == "inflight"
    limiter.release_inflight("t1", "a")
    # had the refused request spent a token, the principal's second token would be gone
    assert limiter.admit("t1", "p", 1, 4, "c", 5).allowed
    assert limiter.admit("t1", "p", 1, 4, "d", 5).reason == "rate"



def test_async_admission_fails_safe_without_redis(clean_state, monkeypatch) -> None:
    import asyncio

    from app.core.config import get_settings
    from app.infra.ratelimit import RateLimiter

    monkeypatch.setattr(get_settings(), "rate_limit_fallback_processes", 2)
    limiter = RateLimiter(redis_url="redis://127.0.0.1:1/0")

    async def scenario() -> list[str]:
        reasons = []
        for lease in ("a", "b", "c"):  # in-flight 4 / 2 processes = 2 per process
            decision = await limiter.admit_async("t", "p", 1000, 1000, lease, 4)
            assert decision.degraded
            reasons.append(decision.reason)
        await limiter.release_inflight_async("t", "a")
        reasons.append((await limiter.admit_async("t", "p", 1000, 1000, "d", 4)).reason)
        return reasons

    assert asyncio.run(scenario()) == ["ok", "ok", "inflight", "ok"]


def test_verified_tokens_are_reused_but_never_past_expiry(monkeypatch) -> None:
    import time

    from app.core import security
    from app.core.config import get_settings
    from app.core.errors import Unauthorized

    token, _ = security.create_access_token("u1", "t1", "admin")
    calls = {"n": 0}
    real = security._verify

    def counting(value):
        calls["n"] += 1
        return real(value)

    monkeypatch.setattr(security, "_verify", counting)
    assert security.decode_access_token(token).tenant_id == "t1"
    assert security.decode_access_token(token).tenant_id == "t1"
    assert calls["n"] == 1

    monkeypatch.setattr(get_settings(), "jwt_expiration_minutes", 1 / 60)  # 1 second
    short, _ = security.create_access_token("u2", "t1", "admin")
    security.decode_access_token(short)
    time.sleep(1.2)
    with pytest.raises(Unauthorized):
        security.decode_access_token(short)  # cached entry expired with the token


def test_lock_connections_never_sit_idle_in_a_transaction() -> None:
    """The DB ends sessions idle in a transaction after 30 s; that would silently drop the lock."""
    from app.db.session import engine
    from app.processing.tracking import execution_lock

    with execution_lock(str(uuid.uuid4())) as owned, engine.connect() as probe:
        assert owned
        states = probe.exec_driver_sql(
            "SELECT state FROM pg_stat_activity WHERE query LIKE 'SELECT pg_try_advisory_lock%%' "
            "AND pid <> pg_backend_pid()").scalars().all()
        assert states and "idle in transaction" not in states


def test_worker_cap_holds_in_postgres_while_redis_is_down(admin, monkeypatch) -> None:
    """Redis unreachable: the tenant's cap is enforced by database slot locks, never bypassed."""
    from celery.exceptions import Retry

    from app.infra.cache import make_redis
    from app.workers import tasks

    with tasks.degraded_slot(admin.tenant_id, 2) as first, tasks.degraded_slot(admin.tenant_id, 2) as second:
        assert first and second
        with tasks.degraded_slot(admin.tenant_id, 2) as third:
            assert not third, "a third job must not run while two hold the tenant's two slots"
    with tasks.degraded_slot(admin.tenant_id, 2) as after_release:
        assert after_release, "slots free again once their holders finish"

    monkeypatch.setattr(tasks, "_slots", lambda: make_redis("redis://127.0.0.1:1/0"))
    assert tasks.acquire_slot(admin.tenant_id, "x", 1) is None  # outage reported, not "admitted"
    ran: list[str] = []
    monkeypatch.setattr(tasks, "_run", lambda task, execution_id, attempt: ran.append(execution_id))
    from app.db.session import SessionLocal
    from app.models import TenantQuota

    with SessionLocal() as db:
        db.get(TenantQuota, admin.tenant_id).max_concurrent_jobs = 1
        db.commit()
    with tasks.degraded_slot(admin.tenant_id, 1) as busy:  # another worker holds the only slot
        assert busy
        with pytest.raises(Retry):
            tasks.process_media_pipeline(_execution(admin.tenant_id))
    assert ran == []
    allowed = _execution(admin.tenant_id)
    tasks.process_media_pipeline(allowed)
    assert ran == [allowed]


def test_inflight_leases_are_renewed_while_requests_run(admin, monkeypatch) -> None:
    from app.infra import ratelimit
    from app.infra.ratelimit import RateLimiter

    monkeypatch.setattr(ratelimit, "INFLIGHT_LEASE_SECONDS", 0.6)
    limiter = RateLimiter()
    long_request, crashed = "long-" + uuid.uuid4().hex, "crashed-" + uuid.uuid4().hex
    key = ratelimit._keys(admin.tenant_id)[2]
    assert limiter.admit(admin.tenant_id, "p", 100, 100, long_request, 10).allowed
    assert limiter.admit(admin.tenant_id, "p", 100, 100, crashed, 10).allowed
    limiter._held.pop(crashed)  # its process died: nobody renews it

    for _ in range(4):  # 1.2 s, twice the lease
        time.sleep(0.3)
        limiter.renew_leases()
    assert limiter.client.zscore(key, long_request) is not None, "a running request must keep counting"
    assert limiter.admit(admin.tenant_id, "p", 100, 100, "probe-" + uuid.uuid4().hex, 1).allowed is False
    limiter.client.zremrangebyscore(key, "-inf", time.time())
    assert limiter.client.zscore(key, crashed) is None, "an orphaned lease must expire"

    limiter.release_inflight(admin.tenant_id, long_request)
    limiter.renew_leases()
    assert limiter.client.zscore(key, long_request) is None, "renewal must never resurrect a released lease"
