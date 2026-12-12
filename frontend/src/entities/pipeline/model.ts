// Processing pipeline contracts (mirrors backend app/schemas/pipelines.py).
import type { Asset } from "../asset";

export type PipelineStatus =
  | "queued"
  | "running"
  | "retrying"
  | "completed"
  | "failed"
  | "cancelled"
  | "dead_lettered";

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

export interface PipelineExecution {
  id: string;
  name: string;
  pipeline_type: string;
  queue?: string;
  status: PipelineStatus | string;
  current_stage?: string | null;
  progress: number;
  cancel_requested: boolean;
  source_asset_id?: string | null;
  parameters: Record<string, unknown>;
  result_summary: Record<string, unknown>;
  error_message?: string | null;
  error_class?: "permanent" | "transient" | "cancelled" | null;
  attempts?: number;
  heartbeat_at?: string | null;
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
  dead_lettered: number;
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
