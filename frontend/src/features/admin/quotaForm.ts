/** Workspace limit form model: human units in the form, bytes on the wire. */
import type { QuotaFields, TenantAdmin, TenantCreateRequest } from "@/entities";

const GIB = 1024 ** 3;

export interface QuotaForm {
  max_storage_gib: number;
  max_upload_size_gib: number;
  max_active_uploads: number;
  max_active_pipelines: number;
  max_concurrent_jobs: number;
  requests_per_second: number;
  burst: number;
  max_inflight_requests: number;
  max_frames_per_pipeline: number;
}

export interface CreateForm extends QuotaForm {
  name: string;
  admin_email: string;
  admin_password: string;
}

export const DEFAULT_QUOTA: QuotaForm = {
  max_storage_gib: 5120,
  max_upload_size_gib: 10,
  max_active_uploads: 20,
  max_active_pipelines: 10,
  max_concurrent_jobs: 4,
  requests_per_second: 500,
  burst: 1000,
  max_inflight_requests: 200,
  max_frames_per_pipeline: 100000,
};

export const DEFAULT_CREATE: CreateForm = { name: "", admin_email: "", admin_password: "", ...DEFAULT_QUOTA };

export interface QuotaFieldSpec {
  key: keyof QuotaForm;
  label: string;
  unit: string;
  min: number;
  max: number;
  info: string;
}

export const QUOTA_FIELDS: QuotaFieldSpec[] = [
  { key: "max_storage_gib", label: "Storage", unit: "GiB", min: 1, max: 1_048_576, info: "Total bytes the workspace can keep." },
  { key: "max_upload_size_gib", label: "Largest file", unit: "GiB", min: 1, max: 10, info: "Maximum size of a single upload." },
  { key: "max_active_uploads", label: "Uploads at once", unit: "uploads", min: 1, max: 1000, info: "Unfinished uploads allowed at the same time." },
  { key: "max_active_pipelines", label: "Processing runs at once", unit: "runs", min: 1, max: 1000, info: "Queued plus running processing runs." },
  { key: "max_concurrent_jobs", label: "Worker slots", unit: "jobs", min: 1, max: 256, info: "Processing stages that may run in parallel for this workspace." },
  { key: "requests_per_second", label: "Request rate", unit: "req/s", min: 1, max: 100_000, info: "Sustained API requests per second." },
  { key: "burst", label: "Burst", unit: "requests", min: 1, max: 200_000, info: "Short bursts above the rate. Never lower than the rate." },
  { key: "max_inflight_requests", label: "Concurrent requests", unit: "requests", min: 1, max: 10_000, info: "Requests being served at the same moment." },
  { key: "max_frames_per_pipeline", label: "Frames per run", unit: "frames", min: 1, max: 2_000_000, info: "Upper bound on frames one run may extract." },
];

export function quotaErrors(form: QuotaForm): Partial<Record<keyof QuotaForm, string>> {
  const errors: Partial<Record<keyof QuotaForm, string>> = {};
  for (const spec of QUOTA_FIELDS) {
    const value = form[spec.key];
    if (!Number.isFinite(value) || !Number.isInteger(value)) errors[spec.key] = "Enter a whole number.";
    else if (value < spec.min || value > spec.max) errors[spec.key] = `Between ${spec.min.toLocaleString()} and ${spec.max.toLocaleString()}.`;
  }
  if (!errors.burst && !errors.requests_per_second && form.burst < form.requests_per_second) errors.burst = "Must be at least the request rate.";
  return errors;
}

export function toQuotaFields(form: QuotaForm): QuotaFields {
  return {
    max_storage_bytes: form.max_storage_gib * GIB,
    max_upload_size_bytes: form.max_upload_size_gib * GIB,
    max_active_uploads: form.max_active_uploads,
    max_active_pipelines: form.max_active_pipelines,
    max_concurrent_jobs: form.max_concurrent_jobs,
    requests_per_second: form.requests_per_second,
    burst: Math.max(form.burst, form.requests_per_second),
    max_inflight_requests: form.max_inflight_requests,
    max_frames_per_pipeline: form.max_frames_per_pipeline,
  };
}

export function toCreateRequest(form: CreateForm): TenantCreateRequest {
  return { name: form.name.trim(), admin_email: form.admin_email.trim(), admin_password: form.admin_password, ...toQuotaFields(form) };
}

export function fromTenant(tenant: TenantAdmin): QuotaForm {
  return {
    max_storage_gib: Math.round(tenant.max_storage_bytes / GIB),
    max_upload_size_gib: Math.round(tenant.max_upload_size_bytes / GIB),
    max_active_uploads: tenant.max_active_uploads,
    max_active_pipelines: tenant.max_active_pipelines,
    max_concurrent_jobs: tenant.max_concurrent_jobs,
    requests_per_second: tenant.requests_per_second,
    burst: tenant.burst,
    max_inflight_requests: tenant.max_inflight_requests,
    max_frames_per_pipeline: tenant.max_frames_per_pipeline,
  };
}
