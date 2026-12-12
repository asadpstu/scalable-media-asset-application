// Tenancy, quota and enforcement contracts (mirrors backend app/schemas/tenancy.py).

export type EnforcementState = "normal" | "throttled" | "suspended";

export interface Enforcement {
  state: EnforcementState;
  reason?: string | null;
  until?: string | null;
  actor?: string | null;
  updated_at?: string | null;
}

export interface QuotaFields {
  max_storage_bytes: number;
  max_active_uploads: number;
  max_active_pipelines: number;
  requests_per_second: number;
  burst: number;
  max_inflight_requests: number;
  max_concurrent_jobs: number;
  max_upload_size_bytes: number;
  max_frames_per_pipeline: number;
}

export interface TenantAdmin extends QuotaFields {
  id: string;
  /** Quota revision; sent back as If-Match. */
  entity_tag: string;
  name: string;
  created_at: string;
  admin_email?: string | null;
  storage_bytes_used: number;
  enforcement: Enforcement;
}

export interface TenantCreateRequest extends QuotaFields {
  name: string;
  admin_email: string;
  admin_password: string;
}

/** A user of one workspace, as a platform administrator sees it. */
export interface UserAdmin {
  id: string;
  email: string;
  role: string;
  is_active: boolean;
  tenant_id: string;
}

export type EnforcementAction = "throttle" | "suspend" | "restore";

export interface EnforcementRequest {
  action: EnforcementAction;
  reason: string;
  duration_seconds?: number | null;
  terminate_workloads?: boolean;
}

export interface EnforcementResult {
  tenant_id: string;
  enforcement: Enforcement;
  cancelled_executions: number;
  termination_requests: number;
}

export interface TenantUsage {
  storage_bytes: number;
  storage_limit_bytes: number;
  active_uploads: number;
  active_upload_limit: number;
  active_pipelines: number;
  active_pipeline_limit: number;
  requests_per_second_limit: number;
  burst_limit: number;
  max_concurrent_jobs: number;
  enforcement_state: EnforcementState | string;
}
