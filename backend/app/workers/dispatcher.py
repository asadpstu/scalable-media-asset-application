"""Transactional-outbox relay: PostgreSQL → Celery broker / OpenSearch.

Several dispatcher replicas can run concurrently: each claims a batch with
``FOR UPDATE SKIP LOCKED`` so no event is processed by two relays at once.
Delivery is at-least-once; every consumer is idempotent (the worker holds a
per-execution advisory lock; search indexing is an idempotent upsert/delete).
Failed events back off exponentially and become ``dead`` after
``DISPATCHER_MAX_ATTEMPTS`` (alerted, replayable via the CLI).
"""
from __future__ import annotations

import random
import signal
import time
from datetime import timedelta

from sqlalchemy import select

from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.db.session import SessionLocal, is_postgres
from app.infra.cache import get_cache
from app.infra.search import get_search
from app.models import Asset, OutboxEvent, OutboxStatus, PipelineExecution, utc_now

from .tasks import process_media_pipeline, queue_for_execution, time_limits_for

logger = get_logger(__name__)
settings = get_settings()
_running = True

IGNORED_EVENTS = {"transformation.registered", "pipeline.completed", "asset.updated.metadata"}


def _publish(db, event: OutboxEvent) -> None:
    """Deliver one event to its consumer; raises on failure."""
    if event.aggregate_type == "pipeline_execution" and event.event_type == "pipeline.queued":
        execution = db.get(PipelineExecution, event.aggregate_id)
        if execution is None:
            return
        source = db.get(Asset, execution.source_asset_id) if execution.source_asset_id else None
        queue = queue_for_execution(execution, source)
        if execution.queue != queue:
            execution.queue = queue
        process_media_pipeline.apply_async(args=[execution.id], queue=queue, **time_limits_for(queue))
        return
    if event.aggregate_type == "asset" and settings.search_enabled:
        search = get_search()
        asset = db.get(Asset, event.aggregate_id)
        if event.event_type == "asset.deleted" or asset is None or asset.status == "deleted":
            search.delete_asset(event.aggregate_id)
        else:
            search.index_asset(asset)
        # results computed before the index caught up must not be reused
        get_cache().bump_generation(f"search:{event.tenant_id}")
        return
    # Other events have no external projection yet; acknowledging keeps the
    # outbox bounded while job_events/audit_events retain the durable history.


def dispatch_once(limit: int | None = None) -> int:
    """Claim and deliver one batch; returns the number of events handled."""
    batch = limit or settings.dispatcher_batch_size
    handled = 0
    with SessionLocal() as db:
        query = (
            select(OutboxEvent)
            .where(OutboxEvent.status == OutboxStatus.PENDING.value, OutboxEvent.next_attempt_at <= utc_now())
            .order_by(OutboxEvent.next_attempt_at, OutboxEvent.created_at)
            .limit(batch)
        )
        if is_postgres(db):
            query = query.with_for_update(skip_locked=True)
        events = list(db.scalars(query))
        for event in events:
            try:
                _publish(db, event)
                event.status = OutboxStatus.PUBLISHED.value
                event.published_at = utc_now()
                event.last_error = None
            except Exception as exc:  # isolate failures per event
                event.attempts += 1
                event.last_error = f"{type(exc).__name__}: {exc}"[:2000]
                if event.attempts >= settings.dispatcher_max_attempts:
                    event.status = OutboxStatus.DEAD.value
                    logger.error("outbox event dead-lettered", extra={"event_id": event.id, "event_type": event.event_type})
                else:
                    backoff = min(600, 2 ** event.attempts) * random.uniform(0.8, 1.2)
                    event.next_attempt_at = utc_now() + timedelta(seconds=backoff)
            handled += 1
        db.commit()  # releases the row locks claimed above
    return handled


def dispatch_execution_now(execution_id: str) -> None:
    """Best-effort immediate publish after commit (the relay guarantees it anyway)."""
    with SessionLocal() as db:
        query = select(OutboxEvent).where(
            OutboxEvent.aggregate_type == "pipeline_execution",
            OutboxEvent.aggregate_id == execution_id,
            OutboxEvent.event_type == "pipeline.queued",
            OutboxEvent.status == OutboxStatus.PENDING.value,
        )
        if is_postgres(db):
            query = query.with_for_update(skip_locked=True)
        for event in db.scalars(query):
            _publish(db, event)
            event.status = OutboxStatus.PUBLISHED.value
            event.published_at = utc_now()
        db.commit()


def _stop(*_args) -> None:
    global _running
    _running = False


def main() -> None:
    configure_logging("media-dispatcher")
    from prometheus_client import start_http_server

    start_http_server(settings.worker_metrics_port)
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    logger.info("outbox dispatcher started")
    while _running:
        try:
            count = dispatch_once()
        except Exception:
            logger.exception("dispatcher iteration failed")
            count = 0
        time.sleep(0.2 if count else 1.0)
    logger.info("outbox dispatcher stopped")


if __name__ == "__main__":
    main()
