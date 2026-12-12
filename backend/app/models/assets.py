"""Media assets: metadata rows that reference immutable S3 objects."""
from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, JSONType, new_uuid, utc_now


class AssetStatus(str, enum.Enum):
    UPLOADING = "uploading"
    VERIFYING = "verifying"
    PROCESSING = "processing"
    AVAILABLE = "available"
    FAILED = "failed"
    DELETED = "deleted"


class AssetVisibility(str, enum.Enum):
    """Who may read an asset's bytes, and how they are delivered.

    private     tenant members only: presigned URLs or the authenticated proxy (default)
    restricted  tenant members only, every read audited; large objects get short-lived URLs
    public      readable without authentication: eligible for CDN delivery
    """

    PRIVATE = "private"
    RESTRICTED = "restricted"
    PUBLIC = "public"


class Asset(Base):
    __tablename__ = "assets"
    __table_args__ = (
        UniqueConstraint("tenant_id", "bucket", "object_key", "object_version", name="uq_asset_object_version"),
        Index("ix_assets_tenant_type_created", "tenant_id", "asset_type", "created_at"),
        Index("ix_assets_tenant_status_created", "tenant_id", "status", "created_at"),
        Index("ix_assets_tenant_filename", "tenant_id", "filename"),
        Index("ix_assets_tenant_created_id", "tenant_id", "created_at", "id"),
        Index("ix_assets_tenant_size_id", "tenant_id", "size_bytes", "id"),  # sort=largest|smallest
        Index("ix_assets_metadata_gin", "metadata", postgresql_using="gin"),
        # The integrity verifier's work queue (migration 0010).
        Index("ix_assets_integrity_unchecked", "id",
              postgresql_where=text("integrity_status IS NULL AND status <> 'deleted'")),
        CheckConstraint("integrity_status IS NULL OR integrity_status IN "
                        "('verified','baselined','mismatch','missing','foreign_key')", name="ck_assets_integrity_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    asset_type: Mapped[str] = mapped_column(String(50), index=True)
    media_type: Mapped[str] = mapped_column(String(100))
    filename: Mapped[str] = mapped_column(String(500))
    bucket: Mapped[str] = mapped_column(String(255))
    object_key: Mapped[str] = mapped_column(Text)
    object_version: Mapped[str] = mapped_column(String(255), default="v1")
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    checksum_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    etag: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default=AssetStatus.AVAILABLE.value, index=True)
    visibility: Mapped[str] = mapped_column(String(16), default=AssetVisibility.PRIVATE.value,
                                            server_default=AssetVisibility.PRIVATE.value)
    metadata_schema_version: Mapped[int] = mapped_column(Integer, default=1)
    metadata_json: Mapped[dict] = mapped_column("metadata", JSONType, default=dict)
    # Denormalized best preview (e.g. the generated thumbnail) so lists need no traversal.
    preview_asset_id: Mapped[str | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL", use_alter=True, name="fk_assets_preview_asset"),
        nullable=True,
    )
    # Set only when the server itself hashed the stored bytes; never from client input.
    checksum_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # verified | baselined | mismatch | missing | foreign_key; NULL = not checked yet (migration 0010).
    integrity_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
