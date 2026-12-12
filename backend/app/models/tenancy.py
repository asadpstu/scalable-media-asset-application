"""Tenants, users, quotas, usage counters and enforcement state."""
from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, text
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
    # Bumped on logout-all, password change and disablement: access tokens carrying an
    # older value are refused on their next request.
    token_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)


class AuthSession(Base):
    """One refresh-token family (a signed-in device). Only an HMAC of the current secret is stored."""

    __tablename__ = "auth_sessions"
    __table_args__ = (
        CheckConstraint("generation >= 0", name="ck_auth_sessions_generation"),
        Index("ix_auth_sessions_active", "user_id", postgresql_where=text("revoked_at IS NULL")),
        Index("ix_auth_sessions_revoked_at", "revoked_at", postgresql_where=text("revoked_at IS NOT NULL")),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    generation: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    refresh_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    previous_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    idle_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(200), nullable=True)
    client_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)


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
