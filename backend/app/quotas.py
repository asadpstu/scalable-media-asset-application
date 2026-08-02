"""Tenant quota calculations and noisy-neighbour enforcement."""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import get_settings
from .models import Asset, PipelineExecution, TenantQuota, UploadSession
from .schemas import TenantUsage


class QuotaExceeded(ValueError):
    """Raised when a tenant would exceed a durable quota."""


def ensure_quota(db: Session, tenant_id: str) -> TenantQuota:
    """Return a tenant quota row, creating a conservative default when absent."""
    quota = db.get(TenantQuota, tenant_id)
    if quota is None:
        settings = get_settings()
        quota = TenantQuota(
            tenant_id=tenant_id,
            max_requests_per_minute=settings.request_rate_limit_per_minute,
        )
        db.add(quota)
        db.flush()
    return quota


def current_usage(db: Session, tenant_id: str) -> TenantUsage:
    quota = ensure_quota(db, tenant_id)
    storage_bytes = int(
        db.scalar(
            select(func.coalesce(func.sum(Asset.size_bytes), 0)).where(
                Asset.tenant_id == tenant_id,
                Asset.status != "deleted",
            )
        )
        or 0
    )
    active_uploads = int(
        db.scalar(
            select(func.count()).select_from(UploadSession).where(
                UploadSession.tenant_id == tenant_id,
                UploadSession.status.in_(["active", "paused", "finalizing"]),
            )
        )
        or 0
    )
    active_pipelines = int(
        db.scalar(
            select(func.count()).select_from(PipelineExecution).where(
                PipelineExecution.tenant_id == tenant_id,
                PipelineExecution.status.in_(["queued", "running", "retrying"]),
            )
        )
        or 0
    )
    return TenantUsage(
        storage_bytes=storage_bytes,
        storage_limit_bytes=quota.max_storage_bytes,
        active_uploads=active_uploads,
        active_upload_limit=quota.max_active_uploads,
        active_pipelines=active_pipelines,
        active_pipeline_limit=quota.max_active_pipelines,
        requests_per_minute_limit=quota.max_requests_per_minute,
    )


def assert_upload_allowed(db: Session, tenant_id: str, size_bytes: int) -> TenantUsage:
    quota = ensure_quota(db, tenant_id)
    usage = current_usage(db, tenant_id)
    if size_bytes > quota.max_upload_size_bytes:
        raise QuotaExceeded(
            f"Upload size exceeds tenant limit of {quota.max_upload_size_bytes} bytes"
        )
    if usage.active_uploads >= quota.max_active_uploads:
        raise QuotaExceeded(
            f"Active upload limit reached ({quota.max_active_uploads})"
        )
    if usage.storage_bytes + size_bytes > quota.max_storage_bytes:
        raise QuotaExceeded("Tenant storage quota would be exceeded")
    return usage


def assert_pipeline_allowed(db: Session, tenant_id: str) -> TenantUsage:
    quota = ensure_quota(db, tenant_id)
    usage = current_usage(db, tenant_id)
    if usage.active_pipelines >= quota.max_active_pipelines:
        raise QuotaExceeded(
            f"Active pipeline limit reached ({quota.max_active_pipelines})"
        )
    return usage
