
export interface CurrentUser {
  id: string;
  email: string;
  role: string;
  tenant_id: string;
  tenant_name: string;
}

export type ProcessedClipMode =
  | "preview_3s"
  | "preview_30s"
  | "full"
  | "none";

export type FrameExtractionMode =
  | "representative"
  | "every_second"
  | "custom_interval"
  | "every_frame"
  | "none";

export type AssetStatus =
  | "uploading"
  | "verifying"
  | "processing"
  | "available"
  | "failed"
  | "deleted";

export interface Asset {
  id: string;
  tenant_id: string;
  asset_type: string;
  media_type: string;
  filename: string;
  bucket: string;
  object_key: string;
  object_version: string;
  size_bytes: number;
  checksum_sha256?: string | null;
  etag?: string | null;
  status: AssetStatus | string;
  metadata_schema_version: number;
  metadata: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface SearchResponse {
  items: Asset[];
  next_cursor: string | null;
  total: number;
  search_backend: "opensearch" | "postgresql";
  facets: Record<string, Record<string, number>>;
}

export interface AssetStatistics {
  total: number;
  total_bytes: number;
  by_status: Record<string, number>;
  by_type: Record<string, number>;
}

export interface TenantUsage {
  storage_bytes: number;
  storage_limit_bytes: number;
  active_uploads: number;
  active_upload_limit: number;
  active_pipelines: number;
  active_pipeline_limit: number;
  requests_per_minute_limit: number;
}

export interface PreviewResponse {
  asset_id: string;
  preview_asset_id: string;
  media_type: string;
  url: string;
  expires_in_seconds: number | null;
}

export interface DeliveryResponse {
  delivery_mode: "cdn" | "presigned_url" | "proxy";
  url: string;
  expires_in_seconds?: number | null;
  range_requests_supported: boolean;
  selected_for: string;
}

export interface LineageEdge {
  transformation_id: string;
  source_asset_id: string;
  target_asset_id: string;
  transformation_type: string;
  transformation_version: string;
  parameters: Record<string, unknown>;
  code_version?: string | null;
  container_image?: string | null;
  created_at?: string | null;
}

export interface LineageGraph {
  focus_asset_id: string;
  nodes: Asset[];
  edges: LineageEdge[];
  truncated: boolean;
  max_depth: number;
}

export interface UploadPart {
  PartNumber: number;
  ETag: string;
  size_bytes: number;
}

export interface UploadSession {
  upload_id: string;
  asset_id: string;
  filename: string;
  media_type: string;
  asset_type: string;
  status: string;
  processing_profile: string;
  processed_clip_mode: ProcessedClipMode;
  frame_extraction_mode: FrameExtractionMode;
  frame_interval_seconds: number | null;
  part_size_bytes: number;
  total_parts: number;
  completed_parts: UploadPart[];
  progress_percent: number;
  created_at: string;
  updated_at: string;
}

export interface UploadCreateResponse extends UploadSession {
  parts: Array<{ part_number: number; url: string }>;
}

export interface UploadCompleteResponse {
  asset: Asset;
  pipeline_execution: PipelineExecution | null;
}

export interface PipelineExecution {
  id: string;
  name: string;
  pipeline_type: string;
  status: string;
  current_stage?: string | null;
  progress: number;
  cancel_requested: boolean;
  source_asset_id?: string | null;
  parameters: Record<string, unknown>;
  result_summary: Record<string, unknown>;
  error_message?: string | null;
  created_at: string;
  started_at?: string | null;
  completed_at?: string | null;
}

export interface ProcessingJob {
  id: string;
  stage: string;
  status: string;
  progress: number;
  retry_count: number;
  input_summary: Record<string, unknown>;
  output_summary: Record<string, unknown>;
  metrics: Record<string, unknown>;
  worker_name?: string | null;
  error_message?: string | null;
  created_at: string;
  started_at?: string | null;
  completed_at?: string | null;
}

export interface PipelineDetail {
  execution: PipelineExecution;
  jobs: ProcessingJob[];
  derived_assets: Asset[];
}

export interface PipelineSummary {
  running: number;
  queued: number;
  completed: number;
  failed: number;
  cancelled: number;
  events_last_hour: number;
  worker_concurrency: number;
  average_duration_seconds: number;
  throughput_last_hour: number;
}

export interface PipelineEvent {
  id: number;
  execution_id: string;
  job_id?: string | null;
  type: string;
  occurred_at: string;
  stage?: string;
  status?: string;
  progress?: number;
  execution_progress?: number;
  error?: string;
  outputs?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface ReadyStatus {
  status: string;
  mode: string;
  components: Record<string, boolean>;
  degraded_capabilities?: string[];
}

export interface TenantAdmin {
  id: string;
  name: string;
  created_at: string;
  admin_email?: string | null;
  max_storage_bytes: number;
  max_active_uploads: number;
  max_active_pipelines: number;
  max_requests_per_minute: number;
  max_upload_size_bytes: number;
  max_frames_per_pipeline: number;
}
