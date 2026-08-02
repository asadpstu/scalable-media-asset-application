"""Pydantic request and response schemas exposed through OpenAPI."""
from datetime import datetime
from typing import Any, Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


ProcessedClipMode: TypeAlias = Literal[
    "preview_3s",
    "preview_30s",
    "full",
    "none",
]

FrameExtractionMode: TypeAlias = Literal[
    "representative",
    "every_second",
    "custom_interval",
    "every_frame",
    "none",
]


class SetupStatus(BaseModel):
    setup_required: bool
    application_name: str = "Scalable Media Asset Server"


class SetupRequest(BaseModel):
    tenant_name: str = Field(min_length=2, max_length=200, examples=["Robotics Platform Team"])
    admin_email: str = Field(min_length=5, max_length=320, examples=["admin@example.com"])
    password: str = Field(min_length=10, max_length=200, description="Initial administrator password")

    @field_validator("admin_email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        normalized = value.strip().lower()
        if "@" not in normalized or normalized.startswith("@") or normalized.endswith("@"):
            raise ValueError("a valid email address is required")
        return normalized


class LoginRequest(BaseModel):
    email: str = Field(description="Registered user email", examples=["admin@example.com"])
    password: str = Field(description="User password")


class TokenResponse(BaseModel):
    access_token: str = Field(description="Signed JWT bearer token")
    token_type: Literal["bearer"] = "bearer"
    expires_in_seconds: int = 28_800


class CurrentUserOut(BaseModel):
    id: str
    email: str
    role: str
    tenant_id: str
    tenant_name: str


class TenantCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=200, examples=["Perception Team"])
    admin_email: str = Field(min_length=5, max_length=320, examples=["admin@perception.example"])
    admin_password: str = Field(min_length=10, max_length=200)
    max_storage_bytes: int = Field(default=5 * 1024**4, ge=1024**3)
    max_active_uploads: int = Field(default=20, ge=1, le=1000)
    max_active_pipelines: int = Field(default=10, ge=1, le=1000)
    max_requests_per_minute: int = Field(default=60_000, ge=60, le=1_200_000)
    max_upload_size_bytes: int = Field(default=10 * 1024**3, ge=5 * 1024**2)
    max_frames_per_pipeline: int = Field(default=100_000, ge=1, le=2_000_000)

    @field_validator("admin_email")
    @classmethod
    def validate_admin_email(cls, value: str) -> str:
        normalized = value.strip().lower()
        if "@" not in normalized or normalized.startswith("@") or normalized.endswith("@"):
            raise ValueError("a valid email address is required")
        return normalized


class TenantQuotaUpdate(BaseModel):
    max_storage_bytes: int | None = Field(default=None, ge=1024**3)
    max_active_uploads: int | None = Field(default=None, ge=1, le=1000)
    max_active_pipelines: int | None = Field(default=None, ge=1, le=1000)
    max_requests_per_minute: int | None = Field(default=None, ge=60, le=1_200_000)
    max_upload_size_bytes: int | None = Field(default=None, ge=5 * 1024**2)
    max_frames_per_pipeline: int | None = Field(default=None, ge=1, le=2_000_000)


class TenantAdminOut(BaseModel):
    id: str
    name: str
    created_at: datetime
    admin_email: str | None = None
    max_storage_bytes: int
    max_active_uploads: int
    max_active_pipelines: int
    max_requests_per_minute: int
    max_upload_size_bytes: int
    max_frames_per_pipeline: int


class ProblemDetail(BaseModel):
    type: str
    title: str
    status: int
    detail: str
    instance: str
    request_id: str | None = None


class AssetCreate(BaseModel):
    asset_type: str = Field(description="Logical media category", examples=["raw_video"])
    media_type: str = Field(description="IANA media type", examples=["video/mp4"])
    filename: str = Field(min_length=1, max_length=500)
    bucket: str | None = Field(default=None, description="Defaults to the configured asset bucket")
    object_key: str = Field(min_length=1, description="Object storage key")
    object_version: str | None = Field(default=None, description="Optional provider version; detected when omitted")
    size_bytes: int = Field(ge=0)
    checksum_sha256: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{64}$")
    metadata: dict[str, Any] = Field(default_factory=dict)
    verify_storage: bool = Field(
        default=True,
        description="Verify that the S3 object exists before durable registration",
    )


class AssetUpdate(BaseModel):
    metadata: dict[str, Any] | None = None
    status: Literal["available", "processing", "failed", "deleted"] | None = None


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
    metadata_schema_version: int
    metadata: dict[str, Any] = Field(validation_alias="metadata_json")
    created_at: datetime
    updated_at: datetime


class AssetSearchRequest(BaseModel):
    query: str | None = Field(default=None, description="Full-text query over filename, key, and metadata")
    asset_types: list[str] = Field(default_factory=list)
    statuses: list[str] = Field(default_factory=list)
    media_types: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict, description="Exact metadata filters")
    page_size: int = Field(default=50, ge=1, le=200)
    cursor: str | None = Field(default=None, description="Opaque cursor returned by the previous page")


class AssetSearchResponse(BaseModel):
    items: list[AssetOut]
    next_cursor: str | None
    total: int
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


class PreviewResponse(BaseModel):
    asset_id: str
    preview_asset_id: str
    media_type: str
    url: str
    expires_in_seconds: int | None = None


class TransformationAssetRef(BaseModel):
    asset_id: str
    role: str = "source"
    ordinal: int = Field(default=0, ge=0)


class TransformationCreate(BaseModel):
    type: str = Field(description="Stable transformation name", examples=["resize"])
    version: str = Field(default="1.0.0", description="Transformation contract version")
    parameters: dict[str, Any] = Field(default_factory=dict)
    inputs: list[TransformationAssetRef] = Field(min_length=1)
    outputs: list[TransformationAssetRef] = Field(min_length=1)
    code_version: str | None = Field(default=None, examples=["git:8e71d42"])
    container_image: str | None = Field(default=None, examples=["media/resize:1.0.0"])
    execution_id: str | None = None

    @field_validator("outputs")
    @classmethod
    def outputs_must_be_unique(cls, value: list[TransformationAssetRef]) -> list[TransformationAssetRef]:
        ids = [item.asset_id for item in value]
        if len(ids) != len(set(ids)):
            raise ValueError("output asset IDs must be unique")
        return value


class LineageNode(BaseModel):
    id: str
    filename: str
    asset_type: str
    media_type: str
    status: str
    depth: int


class LineageEdge(BaseModel):
    transformation_id: str
    source_asset_id: str
    target_asset_id: str
    transformation_type: str
    transformation_version: str
    parameters: dict[str, Any]
    code_version: str | None = None
    container_image: str | None = None
    created_at: datetime | None = None


class LineageGraph(BaseModel):
    focus_asset_id: str
    nodes: list[AssetOut]
    edges: list[LineageEdge]
    truncated: bool = False
    max_depth: int


class UploadCreate(BaseModel):
    filename: str = Field(min_length=1, max_length=500)
    media_type: str
    asset_type: str
    size_bytes: int = Field(gt=0, le=10 * 1024 * 1024 * 1024)
    metadata: dict[str, Any] = Field(default_factory=dict)
    processing_profile: Literal["standard", "thumbnail_only", "upload_only"] = "standard"
    processed_clip_mode: ProcessedClipMode = Field(
        default="preview_30s",
        description=(
            "Processed-video output for standard video ingestion: a 3-second preview, "
            "30-second preview, full-duration optimized H.264 copy, or no processed clip."
        ),
        examples=["preview_30s"],
    )
    frame_extraction_mode: FrameExtractionMode = Field(
        default="representative",
        description=(
            "Frame policy for standard video ingestion: three representative frames, "
            "one per second, a custom interval, every source frame, or no frame assets."
        ),
        examples=["representative"],
    )
    frame_interval_seconds: float | None = Field(
        default=None,
        gt=0,
        le=3600,
        description="Required only when frame_extraction_mode is custom_interval.",
    )

    @model_validator(mode="after")
    def validate_frame_policy(self) -> "UploadCreate":
        if self.frame_extraction_mode == "custom_interval":
            if self.frame_interval_seconds is None:
                raise ValueError("frame_interval_seconds is required for custom_interval")
        else:
            self.frame_interval_seconds = None
        return self


class UploadPart(BaseModel):
    part_number: int = Field(alias="PartNumber", ge=1, le=10_000)
    etag: str = Field(alias="ETag", min_length=1)
    size_bytes: int = Field(default=0, ge=0)

    model_config = ConfigDict(populate_by_name=True)


class UploadPartComplete(BaseModel):
    etag: str = Field(min_length=1)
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
    processing_profile: str
    processed_clip_mode: ProcessedClipMode
    frame_extraction_mode: FrameExtractionMode
    frame_interval_seconds: float | None
    part_size_bytes: int
    total_parts: int
    completed_parts: list[UploadPart]
    progress_percent: int
    created_at: datetime
    updated_at: datetime


class UploadCreateResponse(UploadSessionOut):
    parts: list[dict[str, Any]]


class UploadCompleteResponse(BaseModel):
    asset: AssetOut
    pipeline_execution: "PipelineExecutionOut | None" = None


class PipelineCreate(BaseModel):
    source_asset_id: str
    name: str = Field(default="Standard media ingestion", max_length=200)
    pipeline_type: Literal[
        "standard_media_ingestion", "thumbnail_only", "reindex_only"
    ] = "standard_media_ingestion"
    processed_clip_mode: ProcessedClipMode = Field(
        default="preview_30s",
        description="Processed clip option used by standard video ingestion.",
    )
    frame_extraction_mode: FrameExtractionMode = Field(
        default="representative",
        description="Frame extraction policy used by standard video ingestion.",
    )
    frame_interval_seconds: float | None = Field(
        default=None, gt=0, le=3600, description="Required for custom_interval."
    )

    @model_validator(mode="after")
    def validate_frame_policy(self) -> "PipelineCreate":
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
    status: str
    current_stage: str | None
    progress: int
    cancel_requested: bool
    source_asset_id: str | None
    parameters: dict[str, Any]
    result_summary: dict[str, Any]
    error_message: str | None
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
    events_last_hour: int
    worker_concurrency: int
    average_duration_seconds: float
    throughput_last_hour: int


class TenantUsage(BaseModel):
    storage_bytes: int
    storage_limit_bytes: int
    active_uploads: int
    active_upload_limit: int
    active_pipelines: int
    active_pipeline_limit: int
    requests_per_minute_limit: int


UploadCompleteResponse.model_rebuild()
