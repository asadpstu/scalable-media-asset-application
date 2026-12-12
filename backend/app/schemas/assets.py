"""Asset registration, search and delivery schemas."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator

from app.core.http import entity_tag as _entity_tag

Visibility = Literal["private", "restricted", "public"]

MAX_METADATA_BYTES = 64 * 1024
MAX_METADATA_DEPTH = 8


def _depth(value: Any, level: int = 0) -> int:
    if isinstance(value, dict):
        return max([_depth(v, level + 1) for v in value.values()] or [level + 1])
    if isinstance(value, list):
        return max([_depth(v, level + 1) for v in value] or [level + 1])
    return level


def validate_metadata(value: dict[str, Any]) -> dict[str, Any]:
    import json

    if len(json.dumps(value, default=str)) > MAX_METADATA_BYTES:
        raise ValueError(f"metadata must be at most {MAX_METADATA_BYTES} bytes when serialized")
    if _depth(value) > MAX_METADATA_DEPTH:
        raise ValueError(f"metadata nesting must be at most {MAX_METADATA_DEPTH} levels")
    return value


class AssetCreate(BaseModel):
    asset_type: str = Field(min_length=1, max_length=50, pattern=r"^[a-z0-9_]+$", examples=["raw_video"])
    media_type: str = Field(min_length=3, max_length=100, examples=["video/mp4"])
    filename: str = Field(min_length=1, max_length=500)
    bucket: str | None = Field(default=None, description="Defaults to the configured asset bucket")
    object_key: str = Field(min_length=1, max_length=1024, description="Object key inside the tenant prefix")
    object_version: str | None = Field(default=None, max_length=255)
    size_bytes: int = Field(ge=0, le=10 * 1024**3)
    checksum_sha256: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{64}$",
                                        description="SHA-256 declared by the producer; stored for reproducibility, not verified by the server")
    metadata: dict[str, Any] = Field(default_factory=dict)
    visibility: Visibility = Field(default="private", description="private (default), restricted (audited reads) or public (CDN)")

    @field_validator("metadata")
    @classmethod
    def check_metadata(cls, value):
        return validate_metadata(value)


class AssetUpdate(BaseModel):
    """Metadata is mutable; content is immutable. Status changes are lifecycle-only."""

    metadata: dict[str, Any] | None = None
    visibility: Visibility | None = Field(default=None, description="Changing visibility is audited; making an asset public needs an admin")
    status: Literal["deleted"] | None = Field(default=None, description="Only soft deletion is client-settable")

    @field_validator("metadata")
    @classmethod
    def _check(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        return validate_metadata(value) if value is not None else value


class AssetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: str
    tenant_id: str
    asset_type: str
    media_type: str
    filename: str
    bucket: str
    object_key: str
    object_version: str
    size_bytes: int
    checksum_sha256: str | None = None
    etag: str | None = None
    status: str
    visibility: str = "private"
    metadata_schema_version: int
    metadata: dict[str, Any] = Field(validation_alias="metadata_json")
    preview_asset_id: str | None = None
    integrity_status: str | None = Field(
        default=None, description="verified (matched an expected checksum), baselined (no expectation existed), "
        "mismatch, missing or foreign_key (quarantined); null = not checked yet")
    checksum_verified_at: datetime | None = Field(
        default=None, description="When the server hashed the stored bytes; null means not (yet) verified")
    created_at: datetime
    updated_at: datetime

    @computed_field(description="Revision of this asset; send it back as If-Match to update safely")  # type: ignore[prop-decorator]
    @property
    def entity_tag(self) -> str:
        return _entity_tag(self.id, self.updated_at)


AssetSort = Literal["newest", "oldest", "largest", "smallest", "name_asc", "name_desc"]


class AssetSearchRequest(BaseModel):
    query: str | None = Field(default=None, max_length=200)
    asset_types: list[str] = Field(default_factory=list, max_length=20)
    statuses: list[str] = Field(default_factory=list, max_length=10)
    media_types: list[str] = Field(default_factory=list, max_length=20)
    metadata: dict[str, Any] = Field(default_factory=dict, description="Exact metadata filters (JSONB containment)")
    created_after: datetime | None = None
    created_before: datetime | None = None
    page_size: int = Field(default=50, ge=1, le=200)
    cursor: str | None = Field(default=None, max_length=500, description="Opaque cursor from the previous page")
    include_total: bool = Field(default=False, description="Exact totals are expensive; request only when needed")
    sort: AssetSort = Field(default="newest", description="Result order; a cursor is valid only for the order it came from")


class AssetSearchResponse(BaseModel):
    items: list[AssetOut]
    next_cursor: str | None
    total: int | None = None
    search_backend: Literal["opensearch", "postgresql"]
    facets: dict[str, dict[str, int]] = Field(default_factory=dict)


class AssetStatistics(BaseModel):
    total: int
    total_bytes: int
    by_status: dict[str, int]
    by_type: dict[str, int]


class DeliveryResponse(BaseModel):
    delivery_mode: Literal["cdn", "presigned_url", "proxy"]
    url: str
    expires_in_seconds: int | None = None
    range_requests_supported: bool = True
    selected_for: str
    size_bytes: int
    media_type: str
    etag: str | None = None


class PreviewResponse(BaseModel):
    asset_id: str
    preview_asset_id: str
    media_type: str
    url: str
    expires_in_seconds: int | None = None
