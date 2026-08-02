"""Durable transactional-outbox dispatcher for jobs and search projections."""
from __future__ import annotations

import time

from sqlalchemy import select

from .db import SessionLocal
from .models import Asset, OutboxEvent, PipelineExecution, utc_now
from .search import search_service
from .worker import process_media_pipeline, queue_for_execution


def _mark_published(event_ids: list[str]) -> None:
    if not event_ids:
        return
    with SessionLocal() as db:
        events = list(
            db.scalars(
                select(OutboxEvent).where(
                    OutboxEvent.id.in_(event_ids),
                    OutboxEvent.published_at.is_(None),
                )
            )
        )
        published_at = utc_now()
        for event in events:
            event.published_at = published_at
        db.commit()


def dispatch_execution(execution_id: str) -> bool:
    """Publish one committed pipeline execution to Celery.

    The outbox is marked published only after the broker accepts the task. A
    failure leaves the event available for the polling dispatcher. A duplicate
    broker publication is harmless because the worker holds a PostgreSQL
    advisory lock for the complete execution.
    """
    with SessionLocal() as db:
        execution = db.get(PipelineExecution, execution_id)
        if execution is None:
            return False
        source = db.get(Asset, execution.source_asset_id) if execution.source_asset_id else None
        queue = queue_for_execution(execution, source)

    process_media_pipeline.apply_async(args=[execution_id], queue=queue)

    with SessionLocal() as db:
        event_ids = list(
            db.scalars(
                select(OutboxEvent.id).where(
                    OutboxEvent.aggregate_type == "pipeline_execution",
                    OutboxEvent.aggregate_id == execution_id,
                    OutboxEvent.event_type == "pipeline.queued",
                    OutboxEvent.published_at.is_(None),
                )
            )
        )
    _mark_published(event_ids)
    return True


def _dispatch_asset_projection(event: OutboxEvent) -> bool:
    """Apply one idempotent asset event to the rebuildable search projection."""
    with SessionLocal() as db:
        current = db.get(OutboxEvent, event.id)
        if current is None or current.published_at is not None:
            return False
        asset = db.get(Asset, current.aggregate_id)
        event_type = current.event_type

    if event_type == "asset.deleted":
        search_service.delete_asset(event.aggregate_id, suppress_errors=False)
    elif event_type in {"asset.registered", "asset.updated", "asset.available"}:
        if asset is None:
            # The durable record was removed after the event. Deleting the
            # projection is the idempotent convergence action.
            search_service.delete_asset(event.aggregate_id, suppress_errors=False)
        else:
            search_service.index_asset(asset, refresh=False)
    else:
        return False
    _mark_published([event.id])
    return True


def dispatch_event(event_id: str) -> bool:
    """Dispatch one unpublished outbox event to its idempotent consumer."""
    with SessionLocal() as db:
        event = db.get(OutboxEvent, event_id)
        if event is None or event.published_at is not None:
            return False

    if event.aggregate_type == "pipeline_execution" and event.event_type == "pipeline.queued":
        return dispatch_execution(event.aggregate_id)
    if event.aggregate_type == "asset":
        return _dispatch_asset_projection(event)

    # Transformation and terminal pipeline events currently have no external
    # projection. Mark them acknowledged so the outbox remains operationally
    # bounded while PostgreSQL/audit/job events retain their durable history.
    if event.event_type in {
        "transformation.registered",
        "pipeline.completed",
    }:
        _mark_published([event.id])
        return True
    return False


def dispatch_once(limit: int = 100) -> int:
    """Attempt a bounded ordered batch of unpublished integration events."""
    with SessionLocal() as db:
        event_ids = list(
            db.scalars(
                select(OutboxEvent.id)
                .where(OutboxEvent.published_at.is_(None))
                .order_by(OutboxEvent.created_at, OutboxEvent.id)
                .limit(limit)
            )
        )
    published = 0
    search_touched = False
    for event_id in event_ids:
        try:
            with SessionLocal() as db:
                event = db.get(OutboxEvent, event_id)
                is_asset_event = bool(event and event.aggregate_type == "asset")
            if dispatch_event(event_id):
                published += 1
                search_touched = search_touched or is_asset_event
        except Exception as exc:
            # Keep the durable event unpublished. Later polling converges after
            # Redis/Celery/OpenSearch recovers.
            print(f"[dispatcher] event {event_id} remains pending: {exc}", flush=True)
    if search_touched:
        try:
            search_service.refresh()
        except Exception as exc:
            # Documents may already be indexed but not refreshed. Subsequent
            # batches or normal OpenSearch refresh intervals make them visible.
            print(f"[dispatcher] search refresh deferred: {exc}", flush=True)
    return published


def main() -> None:
    """Continuously recover committed jobs and search projection updates."""
    print("[dispatcher] transactional outbox dispatcher started", flush=True)
    while True:
        count = dispatch_once()
        time.sleep(1 if count else 3)


if __name__ == "__main__":
    main()
