"""Durable execution tracking: locks, stage lifecycle, progress and events."""
from __future__ import annotations

import hashlib
import socket
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.metrics import PIPELINE_STAGE_LATENCY
from app.db import session as db_session
from app.db.session import SessionLocal
from app.models import JobEvent, JobStatus, PipelineExecution, ProcessingJob, TenantEnforcement, utc_now
from app.models.tenancy import EnforcementState

from .errors import MediaProcessingError, PipelineCancelled

WORKER_HOST = socket.gethostname()


def get_engine():
    return db_session.engine




def advisory_lock_key(execution_id: str) -> int:
    """Create a stable signed 64-bit PostgreSQL advisory-lock key."""
    raw = hashlib.sha256(f"media-pipeline:{execution_id}".encode()).digest()[:8]
    return int.from_bytes(raw, byteorder="big", signed=True)


def lock_connection() -> Connection:
    """A direct connection for holding session advisory locks for minutes or hours.

    AUTOCOMMIT is essential: in the default mode the first statement opens a
    transaction that then sits ``idle in transaction`` for the whole job, and the
    database's ``idle_in_transaction_session_timeout`` would end the session and
    silently release the lock mid-run.
    """
    return get_engine().connect().execution_options(isolation_level="AUTOCOMMIT")


@contextmanager
def execution_lock(execution_id: str) -> Iterator[bool]:
    """Hold one execution lock for the complete media-processing attempt.

    PostgreSQL session advisory locks are automatically released when a worker
    process dies and its database connection closes. That allows Celery's late
    acknowledgement redelivery to safely resume a pipeline whose durable state
    is still ``running``. Concurrent duplicate deliveries simply return.
    """
    if get_settings().db_transaction_pooler:
        # A session lock taken through a transaction pooler lands on whichever server
        # connection served that statement, and outlives the caller. Workers connect directly.
        raise RuntimeError("execution_lock needs a direct PostgreSQL connection, not a transaction pooler")
    connection = lock_connection()
    acquired = False
    key = advisory_lock_key(execution_id)
    try:
        acquired = bool(connection.exec_driver_sql("SELECT pg_try_advisory_lock(%s)", (key,)).scalar())
        yield acquired
    finally:
        if acquired:
            try:
                connection.exec_driver_sql("SELECT pg_advisory_unlock(%s)", (key,))
            except Exception:
                # Closing the session releases the advisory lock even when
                # the explicit unlock cannot be executed.
                pass
        connection.close()


STAGE_PROGRESS = {
    "verification": 8,
    "metadata_extraction": 18,
    "processed_clip": 32,
    "frame_extraction": 55,
    "derived_images": 78,
    "visualization": 88,
    "search_indexing": 96,
    "finalization": 100,
}


def emit_event(
    db: Session,
    execution: PipelineExecution,
    event_type: str,
    payload: dict[str, Any],
    job_id: str | None = None,
) -> None:
    db.add(
        JobEvent(
            tenant_id=execution.tenant_id,
            execution_id=execution.id,
            job_id=job_id,
            event_type=event_type,
            payload=payload,
        )
    )


def check_cancel(db: Session, execution: PipelineExecution) -> None:
    """Raise at a safe checkpoint when cancelled, the tenant is suspended, or the reservation is lost."""
    from .workload import ReservationLost, reservation_lost

    if reservation_lost(execution.id):
        raise ReservationLost()
    db.refresh(execution)
    if execution.cancel_requested:
        raise PipelineCancelled("Pipeline cancellation requested")
    enforcement = db.get(TenantEnforcement, execution.tenant_id)
    if enforcement is not None and enforcement.state == EnforcementState.SUSPENDED.value:
        raise PipelineCancelled("Tenant suspended by enforcement policy")


def heartbeat(db: Session, execution: PipelineExecution) -> None:
    """Record liveness so the reaper can tell a slow job from a dead worker."""
    execution.heartbeat_at = utc_now()
    execution.worker_host = WORKER_HOST


@contextmanager
def run_stage(
    execution_id: str,
    stage: str,
    input_summary: dict[str, Any] | None = None,
) -> Iterator[ProcessingJob]:
    """Persist a processing-stage lifecycle and Prometheus duration metric."""
    started = time.perf_counter()
    with SessionLocal() as db:
        execution = db.get(PipelineExecution, execution_id)
        if execution is None:
            raise MediaProcessingError("Pipeline execution no longer exists")
        check_cancel(db, execution)
        prior_attempts = int(
            db.scalar(
                select(func.count())
                .select_from(ProcessingJob)
                .where(
                    ProcessingJob.execution_id == execution_id,
                    ProcessingJob.stage == stage,
                )
            )
            or 0
        )
        job = ProcessingJob(
            tenant_id=execution.tenant_id,
            execution_id=execution.id,
            stage=stage,
            status=JobStatus.RUNNING.value,
            progress=1,
            retry_count=prior_attempts,
            input_summary=input_summary or {},
            worker_name=socket.gethostname(),
            started_at=utc_now(),
        )
        execution.current_stage = stage
        execution.status = JobStatus.RUNNING.value
        heartbeat(db, execution)
        execution.started_at = execution.started_at or utc_now()
        db.add(job)
        db.flush()
        emit_event(
            db,
            execution,
            "stage.started",
            {
                "stage": stage,
                "status": "running",
                "progress": 1,
                "execution_progress": execution.progress,
            },
            job.id,
        )
        db.commit()
        db.refresh(job)

    try:
        yield job
    except Exception as exc:
        with SessionLocal() as db:
            execution = db.get(PipelineExecution, execution_id)
            current = db.get(ProcessingJob, job.id)
            if execution and current:
                current.status = (
                    JobStatus.CANCELLED.value
                    if isinstance(exc, PipelineCancelled)
                    else JobStatus.FAILED.value
                )
                current.error_message = str(exc)[:2000]
                current.completed_at = utc_now()
                current.metrics = {"duration_seconds": round(time.perf_counter() - started, 3)}
                emit_event(
                    db,
                    execution,
                    "stage.failed" if not isinstance(exc, PipelineCancelled) else "stage.cancelled",
                    {
                        "stage": stage,
                        "status": current.status,
                        "error": current.error_message,
                        "execution_progress": execution.progress,
                    },
                    current.id,
                )
                db.commit()
        PIPELINE_STAGE_LATENCY.labels(stage, "cancelled" if isinstance(exc, PipelineCancelled) else "failed").observe(
            time.perf_counter() - started
        )
        raise
    else:
        with SessionLocal() as db:
            execution = db.get(PipelineExecution, execution_id)
            current = db.get(ProcessingJob, job.id)
            if execution and current:
                current.status = JobStatus.COMPLETED.value
                current.progress = 100
                current.completed_at = utc_now()
                current.metrics = {
                    **(current.metrics or {}),
                    "duration_seconds": round(time.perf_counter() - started, 3),
                }
                execution.progress = STAGE_PROGRESS.get(stage, execution.progress)
                emit_event(
                    db,
                    execution,
                    "stage.completed",
                    {
                        "stage": stage,
                        "status": "completed",
                        "progress": 100,
                        "execution_progress": execution.progress,
                        "outputs": current.output_summary,
                    },
                    current.id,
                )
                db.commit()
        PIPELINE_STAGE_LATENCY.labels(stage, "completed").observe(
            time.perf_counter() - started
        )


def update_job(job_id: str, progress: int, output: dict[str, Any] | None = None) -> None:
    with SessionLocal() as db:
        job = db.get(ProcessingJob, job_id)
        if job is None:
            return
        job.progress = max(1, min(progress, 99))
        if output:
            job.output_summary = {**(job.output_summary or {}), **output}
        execution = db.get(PipelineExecution, job.execution_id)
        if execution:
            heartbeat(db, execution)
            emit_event(
                db,
                execution,
                "stage.progress",
                {
                    "stage": job.stage,
                    "status": job.status,
                    "progress": job.progress,
                    "execution_progress": execution.progress,
                    "outputs": job.output_summary,
                },
                job.id,
            )
        db.commit()

