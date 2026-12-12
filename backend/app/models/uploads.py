"""Resumable multipart upload sessions and their durable part receipts."""
from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Float, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, new_uuid, utc_now


class UploadStatus(str, enum.Enum):
    ACTIVE = "active"
    PAUSED = "paused"
    FINALIZING = "finalizing"
    COMPLETED = "completed"
    ABORTED = "aborted"
    EXPIRED = "expired"
    REJECTED = "rejected"


OPEN_UPLOAD_STATUSES = {UploadStatus.ACTIVE.value, UploadStatus.PAUSED.value, UploadStatus.FINALIZING.value}


class UploadSession(Base):
    __tablename__ = "upload_sessions"
    __table_args__ = (
        Index("ix_uploads_tenant_status_created", "tenant_id", "status", "created_at"),
        Index("ix_uploads_status_expires", "status", "expires_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    asset_id: Mapped[str] = mapped_column(ForeignKey("assets.id"), unique=True)
    provider_upload_id: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(30), default=UploadStatus.ACTIVE.value)
    declared_size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    expected_checksum_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    processing_profile: Mapped[str] = mapped_column(String(50), default="standard")
    processed_clip_mode: Mapped[str] = mapped_column(String(30), default="preview_30s")
    frame_extraction_mode: Mapped[str] = mapped_column(String(30), default="representative")
    frame_interval_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    part_size_bytes: Mapped[int] = mapped_column(Integer, default=8 * 1024 * 1024)
    total_parts: Mapped[int] = mapped_column(Integer, default=1)
    failure_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UploadPartRecord(Base):
    """Completed part ETags persisted so a browser can resume after refresh."""

    __tablename__ = "upload_parts"
    __table_args__ = (UniqueConstraint("upload_id", "part_number", name="uq_upload_part_number"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    upload_id: Mapped[str] = mapped_column(ForeignKey("upload_sessions.id", ondelete="CASCADE"), index=True)
    part_number: Mapped[int] = mapped_column(Integer)
    etag: Mapped[str] = mapped_column(String(255))
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
