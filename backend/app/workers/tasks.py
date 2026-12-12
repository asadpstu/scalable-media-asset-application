"""Celery tasks: retry policy, fair per-tenant concurrency and dead-lettering.

Retry policy (decided from the exception class, see ``processing.pipeline.classify``):

* permanent (bad media, policy/quota rejection) → FAILED, never retried;
* transient (S3/DB/network blips) → RETRYING with exponential backoff + jitter,
  up to ``TASK_MAX_RETRIES``; then DEAD_LETTERED for operator review/replay;
* cancelled (user or tenant enforcement) → CANCELLED, never retried.

Admission, in this order:

1. the execution lock (PostgreSQL advisory lock): one worker per execution, so
   a duplicate delivery returns at once and touches nothing else;
2. a tenant slot: one of the tenant's ``max_concurrent_jobs`` PostgreSQL session
   advisory locks, on the same connection as the execution lock (see
   ``workers.admission``). PostgreSQL is the only source of truth, so a Redis
   outage cannot loosen the cap; a crashed worker's slot frees with its session;
   a lost session is detected and the attempt re-queued. A tenant at its cap is
   re-queued with a short delay instead of occupying a worker;
3. only then is the attempt counted, so duplicates never burn retries.
"""
from __future__ import annotations

import random
import socket

import psycopg
from celery.exceptions import Retry, SoftTimeLimitExceeded
from sqlalchemy.exc import DBAPIError, OperationalError

from app.core.config import get_settings
from app.core.context import bind, unbind
from app.core.logging import get_logger
from app.core.metrics import PIPELINE_DEAD_LETTERED, PIPELINE_RETRIES
from app.db.session import SessionLocal
from app.models import Asset, JobEvent, JobStatus, PipelineExecution, TenantQuota, utc_now
from app.processing.errors import PipelineCancelled
from app.processing.pipeline import classify, run_locked
from app.processing.workload import ReservationLost, WorkloadAborted, clear_reservation_lost
from app.workers.admission import reserve
from app.workers.queues import LARGE_MEDIA_QUEUE, MEDIA_QUEUE

from .celery_app import celery_app

logger = get_logger(__name__)
settings = get_settings()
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


def database_unavailable(exc: BaseException) -> bool:
    """PostgreSQL (or PgBouncer) cannot be reached: nothing about the job itself is wrong."""
    if isinstance(exc, (OperationalError, psycopg.OperationalError)):
        return True
    return isinstance(exc, DBAPIError) and bool(exc.connection_invalidated)


@celery_app.task(name="media.process_pipeline", bind=True, acks_late=True, max_retries=None)
def process_media_pipeline(self, execution_id: str) -> None:
    """Entry point. A database outage must never consume the message: with ``acks_late``
    an exception that escapes the task acknowledges it, and an execution whose only
    message was acknowledged would stay ``queued`` forever. Such errors re-schedule
    the delivery instead (the reaper's queued sweep is the second line of defence)."""
    try:
        _admit_and_run(self, execution_id)
    except Retry:
        raise
    except Exception as exc:
        if not database_unavailable(exc):
            raise
        delay = min(60.0, 5.0 * 2 ** min(self.request.retries, 4)) * random.uniform(0.8, 1.2)
        PIPELINE_RETRIES.labels("DatabaseUnavailable").inc()
        logger.warning("database unavailable; delivery re-scheduled",
                       extra={"execution_id": execution_id, "countdown_seconds": round(delay, 1)})
        raise self.retry(countdown=delay, max_retries=None) from exc


def _admit_and_run(self, execution_id: str) -> None:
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
        with reserve(execution_id, tenant_id, limit) as reservation:
            if reservation.state == "duplicate":
                return  # another worker runs this execution; its slot is untouched
            if reservation.state == "full":
                # Fair share: do not hold a worker while the tenant is at its cap.
                raise self.retry(countdown=5 + random.uniform(0, 5), max_retries=None)
            _run(self, execution_id, _count_attempt(execution_id))
    finally:
        clear_reservation_lost(execution_id)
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
    except ReservationLost as exc:
        # The lock session vanished mid-run: stop here and let a fresh attempt re-admit.
        raise task.retry(countdown=5 + random.uniform(0, 5), max_retries=None) from exc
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
