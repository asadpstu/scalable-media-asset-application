"""Tenant quotas, O(1) usage accounting and noisy-neighbour enforcement.

Storage accounting
------------------
``tenant_usage.storage_bytes`` is adjusted with a single conditional UPDATE:

    UPDATE tenant_usage SET storage_bytes = storage_bytes + :n
    WHERE tenant_id = :t AND storage_bytes + :n <= :limit

Zero rows updated means the reservation would exceed the quota. This is race
free under concurrency (row lock on the counter) and O(1), replacing the
previous ``SUM(assets.size_bytes)`` per request. Upload creation reserves the
declared size; completion adjusts to the verified size; abort/expiry/delete
release it. ``reconcile_usage`` repairs drift from the asset table.

Enforcement state machine
-------------------------
normal ──(violations ≥ throttle threshold)──▶ throttled ──(cooldown)──▶ normal
   │                                              │
   └──────(operator or ≥ suspend threshold)───────┴──▶ suspended ──(operator restore / expiry)──▶ normal

* throttled: the tenant's token bucket is halved (admission control).
* suspended: API requests → 403/429, new pipelines rejected, queued pipelines
  cancelled, *running* media processes of only that tenant are terminated by
  process group (see ``app.processing.workload``). Every transition is audited.
"""
from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Conflict, NotFound, QuotaExceeded, TenantThrottled
from app.core.http import entity_tag, require_match
from app.core.metrics import TENANT_ENFORCEMENT_ACTIONS
from app.core.security import hash_password
from app.infra.cache import get_cache
from app.models import (
    Asset,
    AssetStatus,
    AuditEvent,
    JobEvent,
    PipelineExecution,
    Tenant,
    TenantEnforcement,
    TenantQuota,
    TenantUsage,
    UploadSession,
    User,
    utc_now,
)
from app.models.pipelines import ACTIVE_JOB_STATUSES, JobStatus
from app.models.tenancy import EnforcementState
from app.models.uploads import OPEN_UPLOAD_STATUSES
from app.schemas import EnforcementOut, TenantAdminOut, TenantCreateRequest, TenantQuotaUpdate, TenantUsageOut

from .events import audit

if TYPE_CHECKING:
    from .auth import Principal


# --- quotas ------------------------------------------------------------------
def ensure_quota(db: Session, tenant_id: str) -> TenantQuota:
    quota = db.get(TenantQuota, tenant_id)
    if quota is None:
        settings = get_settings()
        quota = TenantQuota(
            tenant_id=tenant_id,
            requests_per_second=settings.default_requests_per_second,
            burst=settings.default_burst,
            max_inflight_requests=settings.default_max_inflight_requests,
            max_concurrent_jobs=settings.default_max_concurrent_jobs,
            max_frames_per_pipeline=settings.processing_max_frames_per_pipeline,
        )
        db.add(quota)
        db.flush()
    return quota


def ensure_usage(db: Session, tenant_id: str) -> TenantUsage:
    usage = db.get(TenantUsage, tenant_id)
    if usage is None:
        usage = TenantUsage(tenant_id=tenant_id, storage_bytes=0)
        db.add(usage)
        db.flush()
    return usage


def reserve_storage(db: Session, tenant_id: str, size_bytes: int) -> None:
    """Atomically add ``size_bytes`` if it fits the quota; raise otherwise."""
    if size_bytes <= 0:
        return
    quota = ensure_quota(db, tenant_id)
    ensure_usage(db, tenant_id)
    result = db.execute(
        update(TenantUsage)
        .where(
            TenantUsage.tenant_id == tenant_id,
            TenantUsage.storage_bytes + size_bytes <= quota.max_storage_bytes,
        )
        .values(storage_bytes=TenantUsage.storage_bytes + size_bytes, updated_at=utc_now())
        .execution_options(synchronize_session=False)
    )
    if result.rowcount == 0:
        raise QuotaExceeded("Tenant storage quota would be exceeded", code="storage_quota_exceeded")


def release_storage(db: Session, tenant_id: str, size_bytes: int) -> None:
    """Return bytes to the tenant budget (never below zero)."""
    if size_bytes <= 0:
        return
    ensure_usage(db, tenant_id)
    db.execute(
        update(TenantUsage)
        .where(TenantUsage.tenant_id == tenant_id)
        .values(
            storage_bytes=func.greatest(TenantUsage.storage_bytes - size_bytes, 0)
            if db.get_bind().dialect.name == "postgresql"
            else func.max(TenantUsage.storage_bytes - size_bytes, 0),
            updated_at=utc_now(),
        )
        .execution_options(synchronize_session=False)
    )


def adjust_storage(db: Session, tenant_id: str, delta: int) -> None:
    """Apply a verified size correction; positive deltas still honour the quota."""
    if delta > 0:
        reserve_storage(db, tenant_id, delta)
    elif delta < 0:
        release_storage(db, tenant_id, -delta)


def reconcile_usage(db: Session, tenant_id: str) -> int:
    """Recompute the counter: usage = committed object bytes + open upload reservations.

    Every byte belongs to exactly one side. An asset still uploading or being
    verified is covered by its upload session's reservation, so it is not
    counted as committed until finalization makes it AVAILABLE.
    """
    committed = int(
        db.scalar(
            select(func.coalesce(func.sum(Asset.size_bytes), 0)).where(
                Asset.tenant_id == tenant_id,
                Asset.status.notin_([AssetStatus.DELETED.value, AssetStatus.UPLOADING.value,
                                     AssetStatus.VERIFYING.value, AssetStatus.FAILED.value]),
            )
        )
        or 0
    )
    reserved = int(
        db.scalar(
            select(func.coalesce(func.sum(UploadSession.declared_size_bytes), 0)).where(
                UploadSession.tenant_id == tenant_id, UploadSession.status.in_(OPEN_UPLOAD_STATUSES)
            )
        )
        or 0
    )
    usage = ensure_usage(db, tenant_id)
    usage.storage_bytes = committed + reserved
    return usage.storage_bytes


def count_active_uploads(db: Session, tenant_id: str) -> int:
    return int(
        db.scalar(
            select(func.count()).select_from(UploadSession).where(
                UploadSession.tenant_id == tenant_id, UploadSession.status.in_(OPEN_UPLOAD_STATUSES)
            )
        )
        or 0
    )


def count_active_pipelines(db: Session, tenant_id: str) -> int:
    return int(
        db.scalar(
            select(func.count()).select_from(PipelineExecution).where(
                PipelineExecution.tenant_id == tenant_id, PipelineExecution.status.in_(ACTIVE_JOB_STATUSES)
            )
        )
        or 0
    )


def assert_upload_allowed(db: Session, tenant_id: str, size_bytes: int) -> None:
    quota = ensure_quota(db, tenant_id)
    assert_not_suspended(db, tenant_id)
    if size_bytes > quota.max_upload_size_bytes:
        raise QuotaExceeded(
            f"Upload size exceeds tenant limit of {quota.max_upload_size_bytes} bytes", code="upload_too_large"
        )
    if count_active_uploads(db, tenant_id) >= quota.max_active_uploads:
        raise QuotaExceeded(f"Active upload limit reached ({quota.max_active_uploads})", code="active_upload_limit")


def assert_pipeline_allowed(db: Session, tenant_id: str) -> None:
    quota = ensure_quota(db, tenant_id)
    assert_not_suspended(db, tenant_id)
    if count_active_pipelines(db, tenant_id) >= quota.max_active_pipelines:
        raise QuotaExceeded(
            f"Active pipeline limit reached ({quota.max_active_pipelines})", code="active_pipeline_limit"
        )


def usage_summary(db: Session, tenant_id: str) -> TenantUsageOut:
    quota = ensure_quota(db, tenant_id)
    usage = ensure_usage(db, tenant_id)
    return TenantUsageOut(
        storage_bytes=usage.storage_bytes,
        storage_limit_bytes=quota.max_storage_bytes,
        active_uploads=count_active_uploads(db, tenant_id),
        active_upload_limit=quota.max_active_uploads,
        active_pipelines=count_active_pipelines(db, tenant_id),
        active_pipeline_limit=quota.max_active_pipelines,
        requests_per_second_limit=quota.requests_per_second,
        burst_limit=quota.burst,
        max_concurrent_jobs=quota.max_concurrent_jobs,
        enforcement_state=enforcement_state(db, tenant_id).state,
    )


# --- enforcement -----------------------------------------------------------------
def enforcement_state(db: Session, tenant_id: str) -> TenantEnforcement:
    row = db.get(TenantEnforcement, tenant_id)
    if row is None:
        row = TenantEnforcement(tenant_id=tenant_id, state=EnforcementState.NORMAL.value)
        db.add(row)
        db.flush()
    elif row.state != EnforcementState.NORMAL.value and row.until is not None:
        until = row.until if row.until.tzinfo else row.until.replace(tzinfo=utc_now().tzinfo)
        if until <= utc_now():  # automatic expiry back to normal
            row.state, row.reason, row.until, row.actor = EnforcementState.NORMAL.value, "expired", None, "system"
    return row


def assert_not_suspended(db: Session, tenant_id: str) -> None:
    if enforcement_state(db, tenant_id).state == EnforcementState.SUSPENDED.value:
        raise TenantThrottled("Tenant is suspended by the enforcement policy", code="tenant_suspended")


def enforcement_out(row: TenantEnforcement) -> EnforcementOut:
    return EnforcementOut.model_validate(row, from_attributes=True)


def apply_enforcement(
    db: Session,
    tenant_id: str,
    action: str,
    *,
    reason: str,
    actor: str,
    actor_user_id: str | None = None,
    duration_seconds: int | None = None,
    terminate_workloads: bool = True,
) -> tuple[TenantEnforcement, int]:
    """Transition a tenant's enforcement state; returns (state, cancelled executions).

    Suspension with ``terminate_workloads`` sets ``cancel_requested`` on the
    tenant's active executions. Worker supervision loops observe that within a
    few seconds and terminate *only those executions'* process groups.
    """
    if db.get(Tenant, tenant_id) is None:
        raise NotFound("Tenant not found", code="tenant_not_found")
    row = enforcement_state(db, tenant_id)
    previous = row.state
    target = {
        "throttle": EnforcementState.THROTTLED,
        "suspend": EnforcementState.SUSPENDED,
        "restore": EnforcementState.NORMAL,
    }[action].value
    row.state = target
    row.reason = reason
    row.actor = actor
    row.until = utc_now() + timedelta(seconds=duration_seconds) if duration_seconds and target != "normal" else None
    cancelled = 0
    if target == EnforcementState.SUSPENDED.value and terminate_workloads:
        executions = list(
            db.scalars(
                select(PipelineExecution).where(
                    PipelineExecution.tenant_id == tenant_id, PipelineExecution.status.in_(ACTIVE_JOB_STATUSES)
                )
            )
        )
        for execution in executions:
            execution.cancel_requested = True
            if execution.status == JobStatus.QUEUED.value:
                # Not started anywhere yet: cancel durably; the task becomes a no-op.
                execution.status = JobStatus.CANCELLED.value
                execution.current_stage = "cancelled"
                execution.completed_at = utc_now()
                execution.error_message = f"Cancelled by tenant enforcement: {reason}"[:2000]
            db.add(
                JobEvent(
                    tenant_id=tenant_id,
                    execution_id=execution.id,
                    event_type="pipeline.termination_requested",
                    payload={"reason": reason, "actor": actor, "status": execution.status},
                )
            )
            cancelled += 1
    db.add(
        AuditEvent(
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            actor=actor,
            action=f"tenant.enforcement.{action}",
            resource_type="tenant",
            resource_id=tenant_id,
            details={
                "from": previous,
                "to": target,
                "reason": reason,
                "duration_seconds": duration_seconds,
                "executions_signalled": cancelled,
            },
        )
    )
    TENANT_ENFORCEMENT_ACTIONS.labels(action).inc()
    return row, cancelled


def evaluate_violations(db: Session, tenant_id: str, violations_in_window: int) -> str | None:
    """Automatic policy: escalate on sustained admission rejections."""
    settings = get_settings()
    row = enforcement_state(db, tenant_id)
    if row.state == EnforcementState.NORMAL.value and violations_in_window >= settings.enforcement_throttle_violations:
        apply_enforcement(
            db, tenant_id, "throttle", reason=f"{violations_in_window} rate-limit violations in window",
            actor="policy", duration_seconds=settings.enforcement_cooldown_seconds,
        )
        return "throttle"
    if row.state == EnforcementState.THROTTLED.value and violations_in_window >= settings.enforcement_suspend_violations:
        apply_enforcement(
            db, tenant_id, "suspend", reason=f"{violations_in_window} violations while throttled",
            actor="policy", duration_seconds=settings.enforcement_cooldown_seconds,
        )
        return "suspend"
    return None


# --- administration ------------------------------------------------------------------
def tenant_admin_payload(db: Session, tenant: Tenant) -> TenantAdminOut:
    quota = ensure_quota(db, tenant.id)
    usage = ensure_usage(db, tenant.id)
    admin_email = db.scalar(
        select(User.email)
        .where(User.tenant_id == tenant.id, User.role.in_(["platform_admin", "admin"]))
        .order_by(User.email)
        .limit(1)
    )
    return TenantAdminOut(
        entity_tag=entity_tag(tenant.id, quota.updated_at),
        id=tenant.id,
        name=tenant.name,
        created_at=tenant.created_at,
        admin_email=admin_email,
        max_storage_bytes=quota.max_storage_bytes,
        max_active_uploads=quota.max_active_uploads,
        max_active_pipelines=quota.max_active_pipelines,
        requests_per_second=quota.requests_per_second,
        burst=quota.burst,
        max_inflight_requests=quota.max_inflight_requests,
        max_concurrent_jobs=quota.max_concurrent_jobs,
        max_upload_size_bytes=quota.max_upload_size_bytes,
        max_frames_per_pipeline=quota.max_frames_per_pipeline,
        storage_bytes_used=usage.storage_bytes,
        enforcement=enforcement_out(enforcement_state(db, tenant.id)),
    )


# --- workspace administration (platform admins) ---------------------------------
def list_tenants(db: Session) -> list[TenantAdminOut]:
    tenants = db.scalars(select(Tenant).order_by(Tenant.created_at, Tenant.id).limit(1000))
    result = [tenant_admin_payload(db, tenant) for tenant in tenants]
    db.commit()  # payloads may lazily create missing quota/usage rows
    return result


def create_tenant(db: Session, admin: Principal, request: TenantCreateRequest) -> TenantAdminOut:
    """A workspace, its first administrator and its quotas, in one transaction."""
    tenant = Tenant(name=request.name.strip())
    db.add(tenant)
    db.flush()
    quota_fields = request.model_dump(exclude={"name", "admin_email", "admin_password"})
    db.add(TenantQuota(tenant_id=tenant.id, **quota_fields))
    db.add(User(tenant_id=tenant.id, email=request.admin_email, password_hash=hash_password(request.admin_password), role="admin"))
    ensure_usage(db, tenant.id)
    audit(db, tenant_id=admin.tenant_id, actor_user_id=admin.user_id, action="tenant.create", resource_type="tenant",
          resource_id=tenant.id, details={"name": tenant.name, "admin_email": request.admin_email})
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise Conflict("Workspace name or administrator email already exists", code="tenant_exists") from exc
    db.refresh(tenant)
    return tenant_admin_payload(db, tenant)


def get_tenant(db: Session, tenant_id: str) -> TenantAdminOut:
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        raise NotFound("Tenant not found", code="tenant_not_found")
    result = tenant_admin_payload(db, tenant)
    db.commit()
    return result


def update_quota(db: Session, admin: Principal, tenant_id: str, request: TenantQuotaUpdate,
                 if_match: str | None = None) -> TenantAdminOut:
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        raise NotFound("Tenant not found", code="tenant_not_found")
    ensure_quota(db, tenant_id)
    quota = db.get(TenantQuota, tenant_id, with_for_update=True, populate_existing=True)
    assert quota is not None
    require_match(if_match, entity_tag(tenant_id, quota.updated_at))
    changes = request.model_dump(exclude_none=True)
    for field, value in changes.items():
        setattr(quota, field, value)
    audit(db, tenant_id=tenant_id, actor_user_id=admin.user_id, action="tenant.quota.update", resource_type="tenant",
          resource_id=tenant_id, details=changes)
    db.commit()
    get_cache().delete(f"limits:{tenant_id}")
    return tenant_admin_payload(db, tenant)
