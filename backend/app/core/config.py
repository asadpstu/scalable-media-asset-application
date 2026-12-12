"""Environment-driven configuration shared by every process type.

All tunables live here so API replicas, workers, the dispatcher and the reaper
read one consistent contract. ``Settings.validate_for_runtime`` refuses to start
a non-local deployment with well-known development secrets.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_INSECURE_SECRETS = {
    "change-me-in-production",
    "local-development-secret-change-in-production",
    "minioadmin",
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)

    # --- identity -----------------------------------------------------------
    app_name: str = "Scalable Media Asset Server"
    service_name: str = "media-api"
    environment: Literal["local", "test", "staging", "production"] = "local"
    api_prefix: str = "/api/v1"
    app_version: str = "4.0.0"
    code_version: str = "git:unknown"
    container_image: str = "scalable-media-asset-server:4.0.0"

    # --- logging / telemetry ------------------------------------------------
    log_level: str = "INFO"
    log_async: bool = True  # write logs from a background thread (request threads never block on stdout)
    # Share of successful, fast requests that get an access-log line (failures and
    # slow requests always do). Prometheus counts every request regardless.
    access_log_sample_rate: float = Field(default=1.0, ge=0.0, le=1.0)
    slow_request_ms: int = Field(default=500, ge=1)
    log_json: bool = True
    otel_enabled: bool = False
    otel_exporter_otlp_endpoint: str = "http://otel-collector:4318"
    otel_sample_ratio: float = Field(default=0.1, ge=0.0, le=1.0)
    worker_metrics_port: int = 9100

    # --- datastores -----------------------------------------------------------
    database_url: str = "postgresql+psycopg://media:media@postgres:5432/media_assets"
    db_pool_size: int = 10
    db_max_overflow: int = 5
    db_pool_timeout_seconds: float = 3.0
    db_statement_timeout_ms: int = 5_000
    # True when DATABASE_URL points at PgBouncer in transaction mode (the API replicas).
    # Startup options cannot pass through it, so the timeouts come from database
    # defaults (migration 0007), and session-level advisory locks are refused.
    db_transaction_pooler: bool = False
    db_lineage_statement_timeout_ms: int = 3_000

    redis_url: str = "redis://redis-cache:6379/0"
    broker_url: str = "redis://redis-broker:6379/0"
    redis_socket_timeout_seconds: float = 0.5

    opensearch_url: str = "http://opensearch:9200"
    opensearch_index: str = "media-assets-v5"
    search_enabled: bool = True

    # --- object storage -----------------------------------------------------
    s3_endpoint_url: str = "http://minio:9000"
    s3_public_endpoint_url: str = "http://localhost:9000"
    s3_access_key: str = "minioadmin"
    s3_secret_key: str = "minioadmin"
    s3_bucket: str = "media-assets"
    s3_region: str = "us-east-1"
    s3_api_connect_timeout_seconds: float = 2.0
    s3_api_read_timeout_seconds: float = 5.0
    s3_api_max_attempts: int = 2
    s3_worker_read_timeout_seconds: float = 120.0
    s3_worker_max_attempts: int = 5
    s3_breaker_failure_threshold: int = 5
    s3_breaker_reset_seconds: float = 15.0

    # --- delivery -------------------------------------------------------------
    cdn_base_url: str | None = None
    cdn_max_asset_bytes: int = 256 * 1024 * 1024
    cdn_asset_types: str = (
        "thumbnail,extracted_frame,annotated_image,derived_visualization,"
        "contact_sheet,processed_clip,crop"
    )
    immutable_cache_control: str = "public, max-age=31536000, immutable"  # public assets only
    private_immutable_cache_control: str = "private, max-age=31536000, immutable"
    private_cache_control: str = "private, max-age=0, no-store"
    presigned_download_ttl_seconds: int = 900
    restricted_download_ttl_seconds: int = Field(default=60, ge=10, le=900)
    proxy_delivery_max_bytes: int = 5 * 1024 * 1024

    # --- uploads --------------------------------------------------------------
    upload_min_part_size_bytes: int = 8 * 1024 * 1024
    upload_max_part_size_bytes: int = 64 * 1024 * 1024
    presigned_upload_ttl_seconds: int = 3600
    upload_session_ttl_hours: int = 24
    upload_url_batch_size: int = 100

    # --- auth -----------------------------------------------------------------
    jwt_secret: str = Field(default="change-me-in-production", min_length=16)
    jwt_algorithm: Literal["HS256", "HS384", "HS512"] = "HS256"
    jwt_issuer: str = "media-asset-server"
    jwt_audience: str = "media-asset-api"
    jwt_expiration_minutes: int = Field(default=15, ge=1, le=60)
    # Refresh sessions: absolute lifetime, idle timeout, and the window in which a
    # concurrent refresh with the just-rotated token is answered 409 instead of
    # being treated as theft.
    refresh_session_absolute_hours: int = Field(default=168, ge=1)
    refresh_session_idle_hours: int = Field(default=24, ge=1)
    refresh_reuse_grace_seconds: int = Field(default=10, ge=0, le=60)
    auth_cookie_secure: bool = True
    auth_cookie_name: str = "smas_refresh"
    login_max_attempts_per_window: int = 10
    login_window_seconds: int = 300
    cors_origins: str = "http://localhost:3000"

    # --- caching --------------------------------------------------------------
    cache_ttl_seconds: int = 120
    principal_cache_ttl_seconds: int = 30
    local_cache_ttl_seconds: float = 5.0
    lineage_cache_ttl_seconds: int = 60
    statistics_cache_ttl_seconds: int = 30
    # Identical searches reuse a result for at most this long (micro-cache for hot queries).
    # Equal to the index refresh interval, so it adds no staleness beyond what search already
    # has; any committed asset change also bumps the tenant's search generation at once.
    search_cache_ttl_seconds: int = Field(default=2, ge=0, le=60)

    # --- admission control / tenancy -----------------------------------------
    default_requests_per_second: int = 500
    default_burst: int = 1_000
    default_max_inflight_requests: int = 200
    replica_max_concurrency: int = 64
    # During a Redis outage each API process enforces limit / N locally; set N to the
    # fleet's maximum number of API processes so the fleet total stays within quota.
    rate_limit_fallback_processes: int = Field(default=60, ge=1)
    default_max_concurrent_jobs: int = 4
    enforcement_throttle_violations: int = 50
    enforcement_suspend_violations: int = 500
    enforcement_window_seconds: int = 60
    enforcement_cooldown_seconds: int = 300
    termination_grace_seconds: float = 10.0

    # --- idempotency ----------------------------------------------------------
    idempotency_ttl_hours: int = 24

    # --- processing -----------------------------------------------------------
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
    processing_max_video_seconds: int = 86_400
    # Decoded-frame budgets: an image or video frame above these is refused before decoding.
    processing_max_image_pixels: int = Field(default=100_000_000, ge=1_000_000)   # ~10k x 10k
    processing_max_video_pixels: int = Field(default=7680 * 4320, ge=1_000_000)   # 8K UHD
    processing_full_clip_timeout_seconds: int = 7_200
    processing_clip_max_width: int = Field(default=1920, ge=320, le=7680)
    processing_stream_source_threshold_bytes: int = 2 * 1024 * 1024 * 1024
    # How often a running worker re-checks it still holds its execution lock and tenant slot.
    worker_slot_check_seconds: float = Field(default=5.0, gt=0, le=60)
    worker_max_memory_per_child_mb: int = Field(default=1536, ge=256)
    # Objects up to this size are hashed (SHA-256) during the request that completes or
    # registers them; larger ones stay VERIFYING until a worker has streamed and hashed them.
    checksum_inline_max_bytes: int = Field(default=64 * 1024 * 1024, ge=0)
    processing_source_url_ttl_seconds: int = 8 * 60 * 60
    worker_concurrency: int = 2
    large_worker_concurrency: int = 1
    task_soft_time_limit_seconds: int = 3 * 60 * 60
    task_large_soft_time_limit_seconds: int = 7 * 60 * 60
    task_max_retries: int = 3
    heartbeat_interval_seconds: int = 15
    heartbeat_stale_seconds: int = 120
    # queued/retrying with no progress event for this long is re-delivered; above the
    # longest retry back-off (300 s) so a scheduled retry is never duplicated
    stalled_execution_seconds: int = Field(default=600, ge=60)
    dispatcher_batch_size: int = 200
    dispatcher_max_attempts: int = 10

    @model_validator(mode="after")
    def _derived(self) -> Settings:
        if self.db_lineage_statement_timeout_ms > self.db_statement_timeout_ms:
            self.db_lineage_statement_timeout_ms = self.db_statement_timeout_ms
        return self

    # ------------------------------------------------------------------
    @property
    def is_production_like(self) -> bool:
        return self.environment in {"staging", "production"}

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def cdn_asset_type_set(self) -> set[str]:
        return {item.strip() for item in self.cdn_asset_types.split(",") if item.strip()}

    @property
    def broker_visibility_timeout_seconds(self) -> int:
        """Broker redelivery must never fire while a task may still be running."""
        return self.task_large_soft_time_limit_seconds + 30 * 60

    def insecure_settings(self) -> list[str]:
        problems: list[str] = []
        if self.jwt_secret in _INSECURE_SECRETS or len(self.jwt_secret) < 32:
            problems.append("JWT_SECRET is a development default or shorter than 32 characters")
        if self.s3_access_key in _INSECURE_SECRETS or self.s3_secret_key in _INSECURE_SECRETS:
            problems.append("S3 credentials are development defaults")
        if "*" in self.cors_origin_list:
            problems.append("CORS_ORIGINS must not contain '*'")
        return problems

    def validate_for_runtime(self) -> None:
        """Fail fast instead of serving traffic with public, well-known secrets."""
        problems = self.insecure_settings()
        if problems and self.is_production_like:
            raise RuntimeError("Refusing to start with insecure configuration: " + "; ".join(problems))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
