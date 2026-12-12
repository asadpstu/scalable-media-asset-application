import { ApiError, request } from "@/shared/api/client";
import type { UploadCompleteResponse, UploadCreateResponse, UploadPart, UploadSession } from "@/entities";

export interface UploadCreateBody {
  filename: string;
  media_type: string;
  asset_type: string;
  size_bytes: number;
  metadata: Record<string, unknown>;
  processing_profile: string;
  processed_clip_mode: string;
  frame_extraction_mode: string;
  frame_interval_seconds: number | null;
}

export const uploadsApi = {
  create: (token: string, body: UploadCreateBody) => request<UploadCreateResponse>("/uploads", { method: "POST", token, body }),
  get: (token: string, id: string) => request<UploadSession>(`/uploads/${id}`, { token }),
  partUrls: (token: string, id: string, partNumbers: number[]) =>
    request<{ parts: Array<{ part_number: number; url: string }> }>(`/uploads/${id}/part-urls`, {
      method: "POST",
      token,
      body: { part_numbers: partNumbers },
      safe: true, // presigning has no side effects
    }),
  recordPart: (token: string, id: string, partNumber: number, etag: string, sizeBytes: number) =>
    request<UploadPart>(`/uploads/${id}/parts/${partNumber}`, { method: "PUT", token, body: { etag, size_bytes: sizeBytes } }),
  pause: (token: string, id: string) => request<UploadSession>(`/uploads/${id}/pause`, { method: "POST", token }),
  resume: (token: string, id: string) => request<UploadSession>(`/uploads/${id}/resume`, { method: "POST", token }),
  complete: (token: string, id: string) =>
    // completion is idempotent server-side (same asset on replay), so retries are safe
    request<UploadCompleteResponse>(`/uploads/${id}/complete`, { method: "POST", token, body: {}, safe: true }),
  abort: (token: string, id: string) => request<void>(`/uploads/${id}`, { method: "DELETE", token }),
};

/** PUT one part straight to object storage via its presigned URL; returns the unquoted ETag. */
export async function putPart(url: string, body: Blob, signal?: AbortSignal): Promise<string> {
  const response = await fetch(url, { method: "PUT", body, signal });
  if (!response.ok) throw new ApiError(response.status, { detail: `Part upload failed (${response.status})` });
  const etag = response.headers.get("ETag");
  if (!etag) throw new ApiError(502, { detail: "Object storage did not return an ETag (check bucket CORS ExposeHeaders)" });
  return etag.replaceAll('"', "");
}
