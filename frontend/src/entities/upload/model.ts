// Resumable upload contracts (mirrors backend app/schemas/uploads.py).
import type { Asset } from "../asset";
import type { FrameExtractionMode, PipelineExecution, ProcessedClipMode } from "../pipeline";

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
  size_bytes?: number;
  checksum_sha256?: string | null;
  expires_at?: string | null;
  failure_reason?: string | null;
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
