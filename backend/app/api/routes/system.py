"""Operational status for the console's live dashboard (platform admins)."""
from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy import func, select

from app.api.deps import Database, PlatformAdmin
from app.core.config import get_settings
from app.infra.cache import get_cache
from app.infra.search import get_search
from app.infra.storage import get_storage
from app.models import OutboxEvent, OutboxStatus, PipelineExecution, TenantEnforcement, utc_now
from app.models.tenancy import EnforcementState
from app.schemas import DependencyStatus, SystemStatus
from app.workers.queues import queue_depths

router = APIRouter(prefix="/system", tags=["Operations"])


@router.get("/status", response_model=SystemStatus, summary="Dependencies, queues, outbox and enforcement overview")
def system_status(_: PlatformAdmin, db: Database) -> SystemStatus:
    settings = get_settings()
    pending, oldest = db.execute(
        select(func.count(), func.min(OutboxEvent.created_at)).where(OutboxEvent.status == OutboxStatus.PENDING.value)
    ).one()
    age = 0.0
    if oldest is not None:
        oldest = oldest if oldest.tzinfo else oldest.replace(tzinfo=utc_now().tzinfo)
        age = max(0.0, (utc_now() - oldest).total_seconds())
    by_status = {k: int(v) for k, v in db.execute(select(PipelineExecution.status, func.count()).group_by(PipelineExecution.status))}
    throttled = int(db.scalar(select(func.count()).select_from(TenantEnforcement).where(
        TenantEnforcement.state != EnforcementState.NORMAL.value)) or 0)
    depths: dict[str, int] = {}
    broker_ok = True
    try:
        depths = queue_depths(settings.broker_url)
    except Exception:
        broker_ok = False
    deps = [
        DependencyStatus(name="postgresql", healthy=True),
        DependencyStatus(name="broker", healthy=broker_ok),
        DependencyStatus(name="redis_cache", healthy=get_cache().ping()),
        DependencyStatus(name="object_storage", healthy=get_storage("api").ping()),
        DependencyStatus(name="opensearch", healthy=get_search().ping()),
    ]
    overall = "ok" if all(d.healthy for d in deps) else "degraded"
    return SystemStatus(status=overall, version=settings.app_version, dependencies=deps, outbox_pending=int(pending or 0),
                        outbox_oldest_age_seconds=round(age, 1), queue_depths=depths, pipelines_by_status=by_status,
                        tenants_throttled=throttled)
