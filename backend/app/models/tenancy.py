"""Tenants, users, quotas, usage counters and enforcement state."""
from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, new_uuid, utc_now


class Tenant(Base):
    __tablename__ = "tenants"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    name: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(30), default="researcher")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class TenantQuota(Base):
    """Durable capacity budget for one tenant (admission + processing limits)."""

    __tablename__ = "tenant_quotas"

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True)
    max_storage_bytes: Mapped[int] = mapped_column(BigInteger, default=5 * 1024**4)
    max_active_uploads: Mapped[int] = mapped_column(Integer, default=20)
    max_active_pipelines: Mapped[int] = mapped_column(Integer, default=10)
    requests_per_second: Mapped[int] = mapped_column(Integer, default=500)
    burst: Mapped[int] = mapped_column(Integer, default=1000)
    max_inflight_requests: Mapped[int] = mapped_column(Integer, default=200)
    max_concurrent_jobs: Mapped[int] = mapped_column(Integer, default=4)
    max_upload_size_bytes: Mapped[int] = mapped_column(BigInteger, default=10 * 1024**3)
    max_frames_per_pipeline: Mapped[int] = mapped_column(Integer, default=100_000)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class TenantUsage(Base):
    """O(1), race-free usage accounting (see services.tenancy.reserve_storage).

    ``storage_bytes`` counts committed object bytes plus reservations held by
    in-flight uploads. Reconciled against ``SUM(assets.size_bytes)`` by the
    ``reconcile-usage`` CLI.
    """

    __tablename__ = "tenant_usage"

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True)
    storage_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class EnforcementState(str, enum.Enum):
    NORMAL = "normal"
    THROTTLED = "throttled"
    SUSPENDED = "suspended"


class TenantEnforcement(Base):
    """Noisy-neighbour state machine: normal → throttled → suspended → normal."""

    __tablename__ = "tenant_enforcement"

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True)
    state: Mapped[str] = mapped_column(String(20), default=EnforcementState.NORMAL.value, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    actor: Mapped[str | None] = mapped_column(String(100), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)
