"""Pipeline executions: create, inspect, cancel, retry, summary and events."""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Conflict, NotFound
from app.core.logging import get_logger
from app.models import (
    Asset,
    AssetStatus,
    JobEvent,
    JobStatus,
    PipelineExecution,
    ProcessingJob,
    Transformation,
    TransformationOutput,
    utc_now,
)
from app.models.pipelines import TERMINAL_JOB_STATUSES
from app.schemas import AssetOut, PipelineCreate, PipelineDetail, PipelineExecutionOut, PipelineSummary, ProcessingJobOut

from . import lineage, tenancy
from .auth import Principal
from .events import audit, outbox

logger = get_logger(__name__)


def create_execution(
    db: Session,
    principal: Principal,
    source_asset_id: str,
    name: str,
    pipeline_type: str,
    parameters: dict[str, Any] | None = None,
    *,
    enforce_quota: bool = True,
) -> PipelineExecution:
    if enforce_quota:
        tenancy.assert_pipeline_allowed(db, principal.tenant_id)
    else:
        tenancy.assert_not_suspended(db, principal.tenant_id)
    execution = PipelineExecution(
        tenant_id=principal.tenant_id,
        source_asset_id=source_asset_id,
        name=name,
        pipeline_type=pipeline_type,
        parameters=parameters or {},
        status=JobStatus.QUEUED.value,
    )
    db.add(execution)
    db.flush()
    audit(db, tenant_id=principal.tenant_id, actor_user_id=principal.user_id, action="pipeline.start",
          resource_type="pipeline_execution", resource_id=execution.id)
    outbox(db, principal.tenant_id, "pipeline_execution", execution.id, "pipeline.queued",
           {"source_asset_id": source_asset_id, "pipeline_type": pipeline_type, "parameters": parameters or {}})
    return execution


def dispatch_now(execution_id: str) -> None:
    """Fast path after commit; the outbox relay guarantees delivery regardless."""
    try:
        from app.workers.dispatcher import dispatch_execution_now

        dispatch_execution_now(execution_id)
    except Exception:
        logger.warning("immediate dispatch deferred to outbox relay", extra={"execution_id": execution_id})


def start(db: Session, principal: Principal, request: PipelineCreate) -> PipelineExecutionOut:
    source = lineage.get_visible_asset(db, principal.tenant_id, request.source_asset_id)
    if source.status not in {AssetStatus.AVAILABLE.value, AssetStatus.FAILED.value}:
        raise Conflict(f"Asset status '{source.status}' cannot start processing", code="asset_not_processable")
    execution = create_execution(
        db, principal, source.id, request.name, request.pipeline_type,
        {
            "processed_clip_mode": request.processed_clip_mode,
            "frame_extraction_mode": request.frame_extraction_mode,
            "frame_interval_seconds": request.frame_interval_seconds,
        },
    )
    db.commit()
    db.refresh(execution)
    dispatch_now(execution.id)
    return PipelineExecutionOut.model_validate(execution)


def _get(db: Session, principal: Principal, execution_id: str) -> PipelineExecution:
    execution = db.get(PipelineExecution, execution_id)
    if execution is None or execution.tenant_id != principal.tenant_id:
        raise NotFound("Pipeline execution not found", code="pipeline_not_found")
    return execution


def list_executions(
    db: Session, principal: Principal, *, limit: int, status: str | None = None, before: str | None = None
) -> list[PipelineExecutionOut]:
    query = select(PipelineExecution).where(PipelineExecution.tenant_id == principal.tenant_id)
    if status:
        query = query.where(PipelineExecution.status == status)
    if before:
        anchor = db.get(PipelineExecution, before)
        if anchor is not None and anchor.tenant_id == principal.tenant_id:
            query = query.where(PipelineExecution.created_at < anchor.created_at)
    rows = db.scalars(query.order_by(PipelineExecution.created_at.desc()).limit(limit))
    return [PipelineExecutionOut.model_validate(row) for row in rows]


def detail(db: Session, principal: Principal, execution_id: str, derived_limit: int = 200) -> PipelineDetail:
    execution = _get(db, principal, execution_id)
    jobs = db.scalars(select(ProcessingJob).where(ProcessingJob.execution_id == execution.id).order_by(ProcessingJob.created_at))
    derived = db.scalars(
        select(Asset)
        .join(TransformationOutput, TransformationOutput.asset_id == Asset.id)
        .join(Transformation, Transformation.id == TransformationOutput.transformation_id)
        .where(
            Transformation.execution_id == execution.id,
            Transformation.tenant_id == principal.tenant_id,
            Asset.status != AssetStatus.DELETED.value,
        )
        .order_by(Asset.created_at)
        .limit(derived_limit)
    )
    return PipelineDetail(
        execution=PipelineExecutionOut.model_validate(execution),
        jobs=[ProcessingJobOut.model_validate(job) for job in jobs],
        derived_assets=[AssetOut.model_validate(asset) for asset in derived],
    )


def cancel(db: Session, principal: Principal, execution_id: str) -> PipelineExecutionOut:
    execution = _get(db, principal, execution_id)
    if execution.status in TERMINAL_JOB_STATUSES:
        return PipelineExecutionOut.model_validate(execution)
    execution.cancel_requested = True
    if execution.status == JobStatus.QUEUED.value:
        execution.status = JobStatus.CANCELLED.value
        execution.current_stage = "cancelled"
        execution.completed_at = utc_now()
    db.add(JobEvent(tenant_id=execution.tenant_id, execution_id=execution.id, event_type="pipeline.cancel_requested",
                    payload={"status": execution.status}))
    audit(db, tenant_id=principal.tenant_id, actor_user_id=principal.user_id, action="pipeline.cancel",
          resource_type="pipeline_execution", resource_id=execution.id)
    db.commit()
    db.refresh(execution)
    return PipelineExecutionOut.model_validate(execution)


def retry(db: Session, principal: Principal, execution_id: str) -> PipelineExecutionOut:
    execution = _get(db, principal, execution_id)
    if execution.status not in {JobStatus.FAILED.value, JobStatus.CANCELLED.value, JobStatus.DEAD_LETTERED.value}:
        raise Conflict("Only failed, cancelled or dead-lettered executions can be retried", code="pipeline_not_retryable")
    tenancy.assert_pipeline_allowed(db, principal.tenant_id)
    execution.status = JobStatus.QUEUED.value
    execution.current_stage = None
    execution.progress = 0
    execution.attempts = 0
    execution.cancel_requested = False
    execution.started_at = None
    execution.completed_at = None
    execution.error_message = None
    execution.error_class = None
    audit(db, tenant_id=principal.tenant_id, actor_user_id=principal.user_id, action="pipeline.retry",
          resource_type="pipeline_execution", resource_id=execution.id)
    outbox(db, principal.tenant_id, "pipeline_execution", execution.id, "pipeline.queued",
           {"source_asset_id": execution.source_asset_id, "reason": "manual_retry"})
    db.commit()
    db.refresh(execution)
    dispatch_now(execution.id)
    return PipelineExecutionOut.model_validate(execution)


def summary(db: Session, principal: Principal) -> PipelineSummary:
    rows = db.execute(
        select(PipelineExecution.status, func.count())
        .where(PipelineExecution.tenant_id == principal.tenant_id)
        .group_by(PipelineExecution.status)
    ).all()
    counts: dict[str, int] = {status: count for status, count in rows}
    hour_ago = utc_now() - timedelta(hours=1)
    events = int(
        db.scalar(select(func.count()).select_from(JobEvent).where(JobEvent.tenant_id == principal.tenant_id, JobEvent.occurred_at >= hour_ago))
        or 0
    )
    recent = db.execute(
        select(PipelineExecution.started_at, PipelineExecution.completed_at).where(
            PipelineExecution.tenant_id == principal.tenant_id,
            PipelineExecution.status == JobStatus.COMPLETED.value,
            PipelineExecution.completed_at >= utc_now() - timedelta(days=1),
            PipelineExecution.started_at.is_not(None),
        )
    ).all()
    durations = [(done - started).total_seconds() for started, done in recent if started and done]
    throughput = sum(1 for _started, done in recent if done and (done if done.tzinfo else done.replace(tzinfo=hour_ago.tzinfo)) >= hour_ago)
    return PipelineSummary(
        running=int(counts.get("running", 0)),
        queued=int(counts.get("queued", 0)) + int(counts.get("retrying", 0)),
        completed=int(counts.get("completed", 0)),
        failed=int(counts.get("failed", 0)),
        cancelled=int(counts.get("cancelled", 0)),
        dead_lettered=int(counts.get("dead_lettered", 0)),
        events_last_hour=events,
        worker_concurrency=get_settings().worker_concurrency,
        average_duration_seconds=round(sum(durations) / len(durations), 2) if durations else 0.0,
        throughput_last_hour=throughput,
    )


def event_payload(event: JobEvent) -> dict[str, Any]:
    return {
        "id": event.id,
        "execution_id": event.execution_id,
        "job_id": event.job_id,
        "type": event.event_type,
        "occurred_at": event.occurred_at.isoformat(),
        **(event.payload or {}),
    }


def events_after(
    db: Session, tenant_id: str, after_id: int, *, execution_id: str | None = None, limit: int = 200
) -> list[dict[str, Any]]:
    query = select(JobEvent).where(JobEvent.tenant_id == tenant_id, JobEvent.id > after_id)
    if execution_id:
        query = query.where(JobEvent.execution_id == execution_id)
    return [event_payload(event) for event in db.scalars(query.order_by(JobEvent.id).limit(limit))]
