"""Environment-driven application configuration."""
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings shared by API, initialization, and worker processes."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)

    app_name: str = "Scalable Media Asset Server"
    environment: str = "local"
    api_prefix: str = "/api/v1"
    code_version: str = "git:assignment-v3.2.0"
    container_image: str = "scalable-media-asset-server/worker:3.2.0"

    database_url: str = "postgresql+psycopg://media:media@postgres:5432/media_assets"
    redis_url: str = "redis://redis:6379/0"
    opensearch_url: str = "http://opensearch:9200"
    opensearch_index: str = "media-assets-v3"

    s3_endpoint_url: str = "http://minio:9000"
    s3_public_endpoint_url: str = "http://localhost:9000"
    s3_access_key: str = "minioadmin"
    s3_secret_key: str = "minioadmin"
    s3_bucket: str = "media-assets"
    s3_region: str = "us-east-1"
    cdn_base_url: str | None = None
    cdn_max_asset_bytes: int = 256 * 1024 * 1024
    cdn_asset_types: str = (
        "thumbnail,extracted_frame,annotated_image,derived_visualization,"
        "contact_sheet,processed_clip,crop"
    )
    immutable_cache_control: str = "public, max-age=31536000, immutable"
    private_cache_control: str = "private, max-age=0, no-store"
    upload_min_part_size_bytes: int = 8 * 1024 * 1024
    upload_max_part_size_bytes: int = 64 * 1024 * 1024
    presigned_upload_ttl_seconds: int = 3600
    presigned_download_ttl_seconds: int = 900
    proxy_delivery_max_bytes: int = 5 * 1024 * 1024

    jwt_secret: str = Field(default="change-me-in-production", min_length=16)
    jwt_algorithm: str = "HS256"
    jwt_expiration_hours: int = 8
    cors_origins: str = "http://localhost:3000"

    request_rate_limit_per_minute: int = 1200000
    cache_ttl_seconds: int = 120
    upload_url_batch_size: int = 100

    processing_frame_count: int = 3
    processing_default_frame_mode: str = "representative"
    processing_max_frames_per_pipeline: int = 100_000
    processing_frame_upload_concurrency: int = 6
    processing_frame_batch_size: int = 250
    processing_frame_extraction_timeout_seconds: int = 21_600
    processing_min_free_disk_bytes: int = 2 * 1024 * 1024 * 1024
    processing_frame_size_safety_factor: float = 2.5
    processing_thumbnail_width: int = 480
    processing_thumbnail_height: int = 270
    processing_max_video_seconds: int = 86400
    processing_full_clip_timeout_seconds: int = 7200
    processing_stream_source_threshold_bytes: int = 2 * 1024 * 1024 * 1024
    processing_source_url_ttl_seconds: int = 8 * 60 * 60
    worker_concurrency: int = 2
    large_worker_concurrency: int = 1

    db_pool_size: int = 8
    db_max_overflow: int = 4
    db_pool_timeout_seconds: int = 10

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def cdn_asset_type_set(self) -> set[str]:
        return {item.strip() for item in self.cdn_asset_types.split(",") if item.strip()}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide immutable settings object."""
    return Settings()
