"""Resumable multipart upload schemas."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .assets import AssetOut, validate_metadata
from .common import FrameExtractionMode, ProcessedClipMode

MAX_UPLOAD_BYTES = 10 * 1024**3


def _frame_policy(model):
    if model.frame_extraction_mode == "custom_interval":
        if model.frame_interval_seconds is None:
            raise ValueError("frame_interval_seconds is required for custom_interval")
    else:
        model.frame_interval_seconds = None
    return model


class UploadCreate(BaseModel):
    filename: str = Field(min_length=1, max_length=500)
    media_type: str = Field(min_length=3, max_length=100)
    asset_type: str = Field(min_length=1, max_length=50, pattern=r"^[a-z0-9_]+$")
    size_bytes: int = Field(gt=0, le=MAX_UPLOAD_BYTES)
    checksum_sha256: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{64}$")
    metadata: dict[str, Any] = Field(default_factory=dict)
    processing_profile: Literal["standard", "thumbnail_only", "upload_only"] = "standard"
    processed_clip_mode: ProcessedClipMode = "preview_30s"
    frame_extraction_mode: FrameExtractionMode = "representative"
    frame_interval_seconds: float | None = Field(default=None, gt=0, le=3600)

    @field_validator("metadata")
    @classmethod
    def check_metadata(cls, value):
        return validate_metadata(value)

    @model_validator(mode="after")
    def validate_frame_policy(self) -> UploadCreate:
        return _frame_policy(self)


class UploadPart(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    part_number: int = Field(alias="PartNumber", ge=1, le=10_000)
    etag: str = Field(alias="ETag", min_length=1, max_length=255)
    size_bytes: int = Field(default=0, ge=0)


class UploadPartComplete(BaseModel):
    etag: str = Field(min_length=1, max_length=255)
    size_bytes: int = Field(ge=0)


class UploadComplete(BaseModel):
    parts: list[UploadPart] | None = Field(default=None, max_length=10_000)


class UploadPartRequest(BaseModel):
    part_numbers: list[int] = Field(min_length=1, max_length=500)


class UploadSessionOut(BaseModel):
    upload_id: str
    asset_id: str
    filename: str
    media_type: str
    asset_type: str
    status: str
    size_bytes: int
    processing_profile: str
    processed_clip_mode: ProcessedClipMode
    frame_extraction_mode: FrameExtractionMode
    frame_interval_seconds: float | None
    part_size_bytes: int
    total_parts: int
    completed_parts: list[UploadPart]
    progress_percent: int
    expires_at: datetime | None = None
    failure_reason: str | None = None
    created_at: datetime
    updated_at: datetime


class UploadCreateResponse(UploadSessionOut):
    parts: list[dict[str, Any]]


class UploadCompleteResponse(BaseModel):
    asset: AssetOut
    pipeline_execution: PipelineExecutionOut | None = None


from .pipelines import PipelineExecutionOut  # noqa: E402  (forward reference)

UploadCompleteResponse.model_rebuild()
