"""Celery workers for real, independently scalable media processing."""
from __future__ import annotations

from celery import Celery

from .config import get_settings
from .db import SessionLocal
from .media_pipeline import PipelineCancelled, process_pipeline
from .models import Asset, JobEvent, JobStatus, PipelineExecution

settings = get_settings()


def queue_for_execution(execution: PipelineExecution, source: Asset | None = None) -> str:
    """Route expensive jobs away from latency-sensitive preview processing."""
    parameters = execution.parameters or {}
    mode = str(parameters.get("processed_clip_mode", "preview_30s"))
    frame_mode = str(parameters.get("frame_extraction_mode", "representative"))
    frame_interval = parameters.get("frame_interval_seconds")
    dense_frame_job = (
        frame_mode in {"every_frame", "every_second"}
        or (frame_mode == "custom_interval" and float(frame_interval or 3600) <= 1.0)
    )
    if mode == "full" or dense_frame_job or (
        source is not None
        and source.size_bytes >= settings.processing_stream_source_threshold_bytes
    ):
        return "media-large"
    return "media"


celery_app = Celery("media-worker", broker=settings.redis_url, backend=settings.redis_url)
celery_app.conf.update(
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_reject_on_worker_lost=True,
    broker_connection_retry_on_startup=True,
    task_track_started=True,
    result_expires=3600,
    task_routes={"media.process_pipeline": {"queue": "media"}},
    task_default_queue="media",
)


@celery_app.task(
    name="media.process_pipeline",
    bind=True,
    autoretry_for=(),
    max_retries=2,
    acks_late=True,
)
def process_media_pipeline(self, execution_id: str) -> None:
    """Execute one durable media pipeline.

    Transient failures are retried with exponential backoff. User-requested
    cancellation is terminal and never retried.
    """
    try:
        process_pipeline(execution_id)
    except PipelineCancelled:
        return
    except Exception as exc:
        countdown = min(30, 2 ** (self.request.retries + 1))
        with SessionLocal() as db:
            execution = db.get(PipelineExecution, execution_id)
            if execution is not None and self.request.retries < self.max_retries:
                execution.status = JobStatus.RETRYING.value
                execution.current_stage = "retrying"
                db.add(
                    JobEvent(
                        tenant_id=execution.tenant_id,
                        execution_id=execution.id,
                        event_type="pipeline.retrying",
                        payload={
                            "status": "retrying",
                            "attempt": self.request.retries + 2,
                            "countdown_seconds": countdown,
                            "error": str(exc)[:1000],
                        },
                    )
                )
                db.commit()
        raise self.retry(exc=exc, countdown=countdown)
