"""ORM models grouped by domain. Importing this package registers all tables."""
from app.db.base import Base, new_uuid, utc_now

from .assets import Asset, AssetStatus, AssetVisibility
from .lineage import LineageClosure, Transformation, TransformationInput, TransformationOutput
from .pipelines import JobEvent, JobStatus, PipelineExecution, ProcessingJob, WorkloadProcess
from .platform import AuditEvent, IdempotencyRecord, OutboxEvent, OutboxStatus
from .tenancy import AuthSession, EnforcementState, Tenant, TenantEnforcement, TenantQuota, TenantUsage, User
from .uploads import UploadPartRecord, UploadSession, UploadStatus

__all__ = [
    "AuthSession",
    "Asset", "AssetStatus", "AssetVisibility",
    "AssetVisibility", "AuditEvent", "Base", "EnforcementState", "IdempotencyRecord",
    "JobEvent", "JobStatus", "LineageClosure", "OutboxEvent", "OutboxStatus", "PipelineExecution",
    "ProcessingJob", "Tenant", "TenantEnforcement", "TenantQuota", "TenantUsage", "Transformation",
    "TransformationInput", "TransformationOutput", "UploadPartRecord", "UploadSession",
    "UploadStatus", "User", "WorkloadProcess", "new_uuid", "utc_now",
]
