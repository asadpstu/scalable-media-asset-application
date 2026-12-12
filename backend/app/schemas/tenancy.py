"""Tenant administration, quota and usage schemas."""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from .common import normalize_email


class QuotaFields(BaseModel):
    max_storage_bytes: int = Field(default=5 * 1024**4, ge=1024**3)
    max_active_uploads: int = Field(default=20, ge=1, le=1000)
    max_active_pipelines: int = Field(default=10, ge=1, le=1000)
    requests_per_second: int = Field(default=500, ge=1, le=100_000)
    burst: int = Field(default=1000, ge=1, le=200_000)
    max_inflight_requests: int = Field(default=200, ge=1, le=10_000)
    max_concurrent_jobs: int = Field(default=4, ge=1, le=256)
    max_upload_size_bytes: int = Field(default=10 * 1024**3, ge=5 * 1024**2, le=10 * 1024**3)
    max_frames_per_pipeline: int = Field(default=100_000, ge=1, le=2_000_000)


class TenantCreateRequest(QuotaFields):
    name: str = Field(min_length=2, max_length=200, examples=["Perception Team"])
    admin_email: str = Field(min_length=5, max_length=320, examples=["admin@perception.example"])
    admin_password: str = Field(min_length=12, max_length=72)

    @field_validator("admin_email")
    @classmethod
    def check_admin_email(cls, value):
        return normalize_email(value)


class TenantQuotaUpdate(BaseModel):
    max_storage_bytes: int | None = Field(default=None, ge=1024**3)
    max_active_uploads: int | None = Field(default=None, ge=1, le=1000)
    max_active_pipelines: int | None = Field(default=None, ge=1, le=1000)
    requests_per_second: int | None = Field(default=None, ge=1, le=100_000)
    burst: int | None = Field(default=None, ge=1, le=200_000)
    max_inflight_requests: int | None = Field(default=None, ge=1, le=10_000)
    max_concurrent_jobs: int | None = Field(default=None, ge=1, le=256)
    max_upload_size_bytes: int | None = Field(default=None, ge=5 * 1024**2, le=10 * 1024**3)
    max_frames_per_pipeline: int | None = Field(default=None, ge=1, le=2_000_000)


class EnforcementOut(BaseModel):
    state: Literal["normal", "throttled", "suspended"]
    reason: str | None = None
    until: datetime | None = None
    actor: str | None = None
    updated_at: datetime | None = None


class TenantAdminOut(QuotaFields):
    id: str
    name: str
    created_at: datetime
    admin_email: str | None = None
    storage_bytes_used: int = 0
    enforcement: EnforcementOut
    entity_tag: str = Field(description="Revision of the quota; send it back as If-Match when updating it")


class EnforcementRequest(BaseModel):
    action: Literal["throttle", "suspend", "restore"]
    reason: str = Field(min_length=3, max_length=500)
    duration_seconds: int | None = Field(default=None, ge=10, le=7 * 24 * 3600)
    terminate_workloads: bool = Field(
        default=True,
        description="For suspend: also terminate this tenant's running media processes (scoped, audited).",
    )


class EnforcementResult(BaseModel):
    tenant_id: str
    enforcement: EnforcementOut
    cancelled_executions: int = 0
    termination_requests: int = 0


class TenantUsageOut(BaseModel):
    storage_bytes: int
    storage_limit_bytes: int
    active_uploads: int
    active_upload_limit: int
    active_pipelines: int
    active_pipeline_limit: int
    requests_per_second_limit: int
    burst_limit: int
    max_concurrent_jobs: int
    enforcement_state: str
