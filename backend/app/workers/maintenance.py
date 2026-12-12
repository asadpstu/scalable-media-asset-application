"""Periodic maintenance loop (one or more replicas; every job is idempotent).

* reaper: RUNNING executions whose heartbeat is stale (worker died without the
  broker redelivering) are re-queued through the outbox;
* upload expiry: abandoned multipart uploads are aborted in S3 and their
  storage reservation released;
* idempotency cleanup: expired records are deleted in bounded batches;
* metrics collector: queue depth, outbox backlog/age, pipeline status counts,
  throttled tenants and dependency health exported for Prometheus/alerts.

Each job takes a cluster-wide PostgreSQL advisory lock so concurrent replicas
do not duplicate work.
"""
from __future__ import annotations

import signal
import time
from datetime import timedelta

from prometheus_client import start_http_server
from sqlalchemy import delete, func, select, text

from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.core.metrics import (
    DEPENDENCY_HEALTH,
    OUTBOX_DEAD,
    OUTBOX_OLDEST_AGE,
    OUTBOX_PENDING,
    PIPELINES_BY_STATUS,
    QUEUE_DEPTH,
    REAPER_REQUEUED,
    TENANTS_THROTTLED,
    UPLOADS_EXPIRED,
)
from app.db.session import SessionLocal, is_postgres
from app.infra.cache import get_cache
from app.infra.search import get_search
from app.infra.storage import get_storage
from app.models import (
    Asset,
    AssetStatus,
    IdempotencyRecord,
    JobEvent,
    JobStatus,
    OutboxEvent,
    OutboxStatus,
    PipelineExecution,
    TenantEnforcement,
    UploadSession,
    utc_now,
)
from app.models.tenancy import EnforcementState
from app.models.uploads import UploadStatus
from app.services import tenancy
from app.services.events import outbox
from app.workers.queues import queue_depths

logger = get_logger(__name__)
settings = get_settings()
_running = True
JOB_LOCKS = {"reaper": 7300501, "uploads": 7300502, "idempotency": 7300503}


def _try_lock(db, key: int) -> bool:
    if not is_postgres(db):
        return True
    return bool(db.execute(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": key}).scalar())


def reap_stale_executions() -> int:
    cutoff = utc_now() - timedelta(seconds=settings.heartbeat_stale_seconds)
    requeued = 0
    with SessionLocal() as db:
        if not _try_lock(db, JOB_LOCKS["reaper"]):
            return 0
        stale = list(
            db.scalars(
                select(PipelineExecution).where(
                    PipelineExecution.status == JobStatus.RUNNING.value,
                    PipelineExecution.heartbeat_at.is_not(None),
                    PipelineExecution.heartbeat_at < cutoff,
                ).limit(100)
            )
        )
        for execution in stale:
            if execution.cancel_requested:
                execution.status = JobStatus.CANCELLED.value
                execution.completed_at = utc_now()
                continue
            execution.status = JobStatus.RETRYING.value
            execution.heartbeat_at = None
            db.add(JobEvent(tenant_id=execution.tenant_id, execution_id=execution.id,
                            event_type="pipeline.requeued", payload={"status": "retrying", "reason": "stale_heartbeat"}))
            outbox(db, execution.tenant_id, "pipeline_execution", execution.id, "pipeline.queued",
                   {"reason": "reaper_stale_heartbeat"})
            requeued += 1
        db.commit()
    REAPER_REQUEUED.inc(requeued)
    return requeued


def expire_uploads() -> int:
    expired = 0
    storage = get_storage("worker")
    with SessionLocal() as db:
        if not _try_lock(db, JOB_LOCKS["uploads"]):
            return 0
        rows = list(
            db.scalars(
                select(UploadSession).where(
                    UploadSession.status.in_([UploadStatus.ACTIVE.value, UploadStatus.PAUSED.value]),
                    UploadSession.expires_at.is_not(None),
                    UploadSession.expires_at < utc_now(),
                ).limit(100)
            )
        )
        for upload in rows:
            asset = db.get(Asset, upload.asset_id)
            try:
                if asset is not None:
                    storage.abort_multipart_upload(asset.object_key, upload.provider_upload_id)
            except Exception:
                logger.warning("multipart abort failed; will retry", extra={"upload_id": upload.id})
                continue
            upload.status = UploadStatus.EXPIRED.value
            upload.failure_reason = "expired"
            if asset is not None:
                asset.status = AssetStatus.FAILED.value
            tenancy.release_storage(db, upload.tenant_id, upload.declared_size_bytes)
            expired += 1
        db.commit()
    UPLOADS_EXPIRED.inc(expired)
    return expired


def purge_idempotency() -> int:
    with SessionLocal() as db:
        if not _try_lock(db, JOB_LOCKS["idempotency"]):
            return 0
        ids = list(db.scalars(select(IdempotencyRecord.id).where(IdempotencyRecord.expires_at < utc_now()).limit(5000)))
        if ids:
            db.execute(delete(IdempotencyRecord).where(IdempotencyRecord.id.in_(ids)))
        db.commit()
        return len(ids)


def collect_metrics() -> None:
    with SessionLocal() as db:
        pending = db.execute(
            select(func.count(), func.min(OutboxEvent.created_at)).where(OutboxEvent.status == OutboxStatus.PENDING.value)
        ).one()
        OUTBOX_PENDING.set(int(pending[0] or 0))
        oldest = pending[1]
        if oldest is not None:
            if oldest.tzinfo is None:
                oldest = oldest.replace(tzinfo=utc_now().tzinfo)
            OUTBOX_OLDEST_AGE.set(max(0.0, (utc_now() - oldest).total_seconds()))
        else:
            OUTBOX_OLDEST_AGE.set(0)
        OUTBOX_DEAD.set(int(db.scalar(select(func.count()).select_from(OutboxEvent).where(OutboxEvent.status == OutboxStatus.DEAD.value)) or 0))
        counts: dict[str, int] = {status: int(count) for status, count in db.execute(
            select(PipelineExecution.status, func.count()).group_by(PipelineExecution.status))}
        for status in JobStatus:
            PIPELINES_BY_STATUS.labels(status.value).set(int(counts.get(status.value, 0)))
        TENANTS_THROTTLED.set(
            int(db.scalar(select(func.count()).select_from(TenantEnforcement).where(
                TenantEnforcement.state != EnforcementState.NORMAL.value)) or 0)
        )
        DEPENDENCY_HEALTH.labels("postgresql").set(1)
    try:
        for queue, depth in queue_depths(settings.broker_url).items():
            QUEUE_DEPTH.labels(queue).set(depth)
        DEPENDENCY_HEALTH.labels("broker").set(1)
    except Exception:
        DEPENDENCY_HEALTH.labels("broker").set(0)
    DEPENDENCY_HEALTH.labels("redis_cache").set(1 if get_cache().ping() else 0)
    DEPENDENCY_HEALTH.labels("object_storage").set(1 if get_storage("worker").ping() else 0)
    DEPENDENCY_HEALTH.labels("opensearch").set(1 if get_search().ping() else 0)


def _stop(*_args) -> None:
    global _running
    _running = False


def main() -> None:
    configure_logging("media-maintenance")
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    start_http_server(settings.worker_metrics_port)
    logger.info("maintenance loop started")
    last: dict[str, float] = {}
    schedule = {"metrics": 10, "reaper": 30, "uploads": 300, "idempotency": 3600}
    jobs = {"metrics": collect_metrics, "reaper": reap_stale_executions, "uploads": expire_uploads, "idempotency": purge_idempotency}
    while _running:
        now = time.monotonic()
        for name, interval in schedule.items():
            if now - last.get(name, 0) >= interval:
                last[name] = now
                try:
                    jobs[name]()
                except Exception:
                    logger.exception("maintenance job failed", extra={"job": name})
        time.sleep(1)


if __name__ == "__main__":
    main()
