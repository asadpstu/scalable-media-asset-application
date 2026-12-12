"""Celery tasks: retry policy, fair per-tenant concurrency and dead-lettering.

Retry policy (decided from the exception class, see ``processing.pipeline.classify``):

* permanent (bad media, policy/quota rejection) → FAILED, never retried;
* transient (S3/DB/network blips) → RETRYING with exponential backoff + jitter,
  up to ``TASK_MAX_RETRIES``; then DEAD_LETTERED for operator review/replay;
* cancelled (user or tenant enforcement) → CANCELLED, never retried.

Admission, in this order:

1. the execution lock (PostgreSQL advisory lock): one worker per execution, so
   a duplicate delivery returns at once and touches nothing else;
2. a tenant slot: a renewable lease in a Redis sorted set (member = execution,
   score = lease expiry). The holder renews it while it runs, so a job of any
   length keeps its slot, and a crashed worker's lease simply expires. A tenant
   over ``max_concurrent_jobs`` is re-queued with a short delay instead of
   occupying a worker (no head-of-line blocking);
3. only then is the attempt counted, so duplicates never burn retries.
"""
from __future__ import annotations

import random
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

import redis
from celery.exceptions import SoftTimeLimitExceeded

from app.core.config import get_settings
from app.core.context import bind, unbind
from app.core.logging import get_logger
from app.core.metrics import PIPELINE_DEAD_LETTERED, PIPELINE_RETRIES, SLOT_ADMISSIONS
from app.db.session import SessionLocal
from app.infra.cache import make_redis
from app.models import Asset, JobEvent, JobStatus, PipelineExecution, TenantQuota, utc_now
from app.processing.errors import PipelineCancelled
from app.processing.pipeline import classify, run_locked
from app.processing.tracking import execution_lock
from app.processing.workload import WorkloadAborted
from app.workers.queues import LARGE_MEDIA_QUEUE, MEDIA_QUEUE

from .celery_app import celery_app

logger = get_logger(__name__)
settings = get_settings()
SLOT_LEASE_SECONDS = 120  # renewed every third of this while the job runs

# KEYS[1] = tenant slot set; ARGV = execution id, limit, now, lease expiry
ACQUIRE_SLOT = """
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', ARGV[3])
if redis.call('ZSCORE', KEYS[1], ARGV[1]) then
  redis.call('ZADD', KEYS[1], ARGV[4], ARGV[1])
  return 1
end
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[2]) then return 0 end
redis.call('ZADD', KEYS[1], ARGV[4], ARGV[1])
redis.call('EXPIRE', KEYS[1], 86400)
return 1
"""

_redis: redis.Redis | None = None


def _slots() -> redis.Redis:
    global _redis
    if _redis is None:
        _redis = make_redis(settings.broker_url)
    return _redis


def queue_for_execution(execution: PipelineExecution, source: Asset | None = None) -> str:
    """Route expensive work away from latency-sensitive previews."""
    parameters = execution.parameters or {}
    mode = str(parameters.get("processed_clip_mode", "preview_30s"))
    frame_mode = str(parameters.get("frame_extraction_mode", "representative"))
    frame_interval = parameters.get("frame_interval_seconds")
    dense = frame_mode in {"every_frame", "every_second"} or (
        frame_mode == "custom_interval" and float(frame_interval or 3600) <= 1.0
    )
    large_source = source is not None and source.size_bytes >= settings.processing_stream_source_threshold_bytes
    return LARGE_MEDIA_QUEUE if mode == "full" or dense or large_source else MEDIA_QUEUE


def time_limits_for(queue: str) -> dict[str, int]:
    """Per-queue Celery time limits: large media gets its own, longer budget."""
    soft = settings.task_large_soft_time_limit_seconds if queue == LARGE_MEDIA_QUEUE else settings.task_soft_time_limit_seconds
    return {"soft_time_limit": soft, "time_limit": soft + 300}


def _slot_key(tenant_id: str) -> str:
    return f"slots:{tenant_id}"


def acquire_slot(tenant_id: str, execution_id: str, limit: int) -> bool | None:
    """Take (or renew) this execution's lease on one of the tenant's slots.

    Returns ``None`` when the slot store (Redis) is unreachable, so the caller can
    switch to the PostgreSQL fallback instead of admitting without a limit.
    """
    now = time.time()
    try:
        return bool(_slots().eval(ACQUIRE_SLOT, 1, _slot_key(tenant_id), execution_id, str(limit), str(now), str(now + SLOT_LEASE_SECONDS)))
    except redis.RedisError:
        return None


@contextmanager
def degraded_slot(tenant_id: str, limit: int) -> Iterator[bool]:
    """Tenant concurrency cap while Redis is down: ``limit`` PostgreSQL advisory locks.

    A job runs only while it holds one of the tenant's ``limit`` slot locks, so the
    cap holds across every worker process in the cluster. The locks live on a direct
    connection and are released automatically if the worker dies. Jobs admitted
    through Redis just before an outage keep running, so during the switch-over the
    tenant can briefly run up to twice its cap; never unbounded.
    """
    from app.processing.tracking import advisory_lock_key, lock_connection

    connection = lock_connection()
    held: int | None = None
    try:
        for slot in range(max(1, limit)):
            key = advisory_lock_key(f"tenant-slot:{tenant_id}:{slot}")
            if connection.exec_driver_sql("SELECT pg_try_advisory_lock(%s)", (key,)).scalar():
                held = key
                break
        yield held is not None
    finally:
        if held is not None:
            try:
                connection.exec_driver_sql("SELECT pg_advisory_unlock(%s)", (held,))
            except Exception:
                pass  # closing the connection releases it
        connection.close()


def release_slot(tenant_id: str, execution_id: str) -> None:
    try:
        _slots().zrem(_slot_key(tenant_id), execution_id)
    except redis.RedisError:
        pass  # the lease expires on its own


@contextmanager
def _renewing(tenant_id: str, execution_id: str) -> Iterator[None]:
    """Renew the lease in the background for as long as the job runs."""
    stop = threading.Event()

    def renew() -> None:
        while not stop.wait(SLOT_LEASE_SECONDS / 3):
            now = time.time()
            try:
                _slots().zadd(_slot_key(tenant_id), {execution_id: now + SLOT_LEASE_SECONDS}, xx=True)
            except redis.RedisError:
                pass

    thread = threading.Thread(target=renew, name=f"slot-lease-{execution_id[:8]}", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=5)


def _transition(execution_id: str, status: str, event: str, payload: dict) -> None:
    with SessionLocal() as db:
        execution = db.get(PipelineExecution, execution_id)
        if execution is None:
            return
        execution.status = status
        execution.current_stage = status
        if status in {JobStatus.FAILED.value, JobStatus.DEAD_LETTERED.value}:
            execution.completed_at = utc_now()
        db.add(JobEvent(tenant_id=execution.tenant_id, execution_id=execution.id, event_type=event, payload=payload))
        db.commit()


@celery_app.task(name="media.process_pipeline", bind=True, acks_late=True, max_retries=None)
def process_media_pipeline(self, execution_id: str) -> None:
    with SessionLocal() as db:
        execution = db.get(PipelineExecution, execution_id)
        if execution is None or execution.status in {
            JobStatus.COMPLETED.value, JobStatus.CANCELLED.value, JobStatus.DEAD_LETTERED.value,
        }:
            return
        tenant_id = execution.tenant_id
        quota = db.get(TenantQuota, tenant_id)
        limit = quota.max_concurrent_jobs if quota else settings.default_max_concurrent_jobs

    tokens = bind(tenant_id=tenant_id, execution_id=execution_id)
    try:
        with execution_lock(execution_id) as owned:
            if not owned:
                return  # duplicate delivery: another worker runs this execution
            admitted = acquire_slot(tenant_id, execution_id, limit)
            if admitted is None:  # Redis unreachable: the cap is enforced in PostgreSQL instead
                SLOT_ADMISSIONS.labels("degraded").inc()
                logger.warning("tenant slot store unavailable; enforcing the cap with database locks")
                with degraded_slot(tenant_id, limit) as held:
                    if not held:
                        SLOT_ADMISSIONS.labels("deferred").inc()
                        raise self.retry(countdown=5 + random.uniform(0, 5), max_retries=None)
                    _run(self, execution_id, _count_attempt(execution_id))
                return
            if not admitted:
                # Fair share: do not hold a worker while the tenant is at its cap.
                SLOT_ADMISSIONS.labels("deferred").inc()
                raise self.retry(countdown=5 + random.uniform(0, 5), max_retries=None)
            SLOT_ADMISSIONS.labels("redis").inc()
            try:
                attempt = _count_attempt(execution_id)
                with _renewing(tenant_id, execution_id):
                    _run(self, execution_id, attempt)
            finally:
                release_slot(tenant_id, execution_id)
    finally:
        unbind(tokens)


def _count_attempt(execution_id: str) -> int:
    with SessionLocal() as db:
        execution = db.get(PipelineExecution, execution_id)
        assert execution is not None
        execution.attempts = (execution.attempts or 0) + 1
        execution.worker_host = socket.gethostname()
        db.commit()
        return execution.attempts


def _run(task, execution_id: str, attempt: int) -> None:
    try:
        run_locked(execution_id)
    except (PipelineCancelled, WorkloadAborted):
        return
    except SoftTimeLimitExceeded as exc:
        _transition(execution_id, JobStatus.FAILED.value, "pipeline.failed",
                    {"status": "failed", "error": "task time limit exceeded", "error_class": "permanent"})
        logger.error("pipeline time limit exceeded", exc_info=exc)
    except Exception as exc:
        kind = classify(exc)
        if kind == "permanent":
            return  # pipeline already persisted FAILED with error details
        if attempt <= settings.task_max_retries:
            countdown = min(300, 2 ** attempt * 5) * random.uniform(0.8, 1.2)
            PIPELINE_RETRIES.labels(type(exc).__name__).inc()
            _transition(execution_id, JobStatus.RETRYING.value, "pipeline.retrying", {
                "status": "retrying", "attempt": attempt + 1, "countdown_seconds": round(countdown, 1),
                "error": str(exc)[:1000], "error_class": kind,
            })
            raise task.retry(exc=exc, countdown=countdown, max_retries=None) from exc
        PIPELINE_DEAD_LETTERED.labels(type(exc).__name__).inc()
        _transition(execution_id, JobStatus.DEAD_LETTERED.value, "pipeline.dead_lettered", {
            "status": "dead_lettered", "attempts": attempt, "error": str(exc)[:1000],
        })
        logger.error("pipeline dead-lettered", extra={"attempts": attempt}, exc_info=exc)
