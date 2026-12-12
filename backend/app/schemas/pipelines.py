"""Pipeline execution, job and live-event schemas."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .assets import AssetOut
from .common import FrameExtractionMode, ProcessedClipMode


class PipelineCreate(BaseModel):
    source_asset_id: str = Field(min_length=36, max_length=36)
    name: str = Field(default="Standard media ingestion", max_length=200)
    pipeline_type: Literal["standard_media_ingestion", "thumbnail_only", "reindex_only", "integrity_check"] = "standard_media_ingestion"
    processed_clip_mode: ProcessedClipMode = "preview_30s"
    frame_extraction_mode: FrameExtractionMode = "representative"
    frame_interval_seconds: float | None = Field(default=None, gt=0, le=3600)

    @model_validator(mode="after")
    def validate_frame_policy(self) -> PipelineCreate:
        if self.frame_extraction_mode == "custom_interval":
            if self.frame_interval_seconds is None:
                raise ValueError("frame_interval_seconds is required for custom_interval")
        else:
            self.frame_interval_seconds = None
        return self


class PipelineExecutionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    pipeline_type: str
    queue: str = "media"
    status: str
    current_stage: str | None
    progress: int
    attempts: int = 0
    cancel_requested: bool
    source_asset_id: str | None
    parameters: dict[str, Any]
    result_summary: dict[str, Any]
    error_message: str | None
    error_class: str | None = None
    heartbeat_at: datetime | None = None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


class ProcessingJobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    stage: str
    status: str
    progress: int
    retry_count: int
    input_summary: dict[str, Any]
    output_summary: dict[str, Any]
    metrics: dict[str, Any]
    worker_name: str | None
    error_message: str | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


class PipelineDetail(BaseModel):
    execution: PipelineExecutionOut
    jobs: list[ProcessingJobOut]
    derived_assets: list[AssetOut]


class PipelineSummary(BaseModel):
    running: int
    queued: int
    completed: int
    failed: int
    cancelled: int
    dead_lettered: int = 0
    events_last_hour: int
    worker_concurrency: int
    average_duration_seconds: float
    throughput_last_hour: int


class PipelineEvent(BaseModel):
    id: int
    execution_id: str
    job_id: str | None
    event_type: str
    payload: dict[str, Any]
    occurred_at: datetime
