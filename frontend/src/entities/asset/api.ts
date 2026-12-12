import { ApiError, request } from "@/shared/api/client";
import type {
  Asset,
  AssetVisibility,
  AssetSearchRequest,
  AssetStatistics,
  DeliveryResponse,
  PipelineExecution,
  PreviewResponse,
  SearchResponse,
} from "@/entities";

export const assetsApi = {
  search: (token: string, body: AssetSearchRequest, signal?: AbortSignal) =>
    // a read sent as POST (filters travel in the body), so it may be retried
    request<SearchResponse>("/assets/search", { method: "POST", token, body, signal, safe: true }),
  get: (token: string, id: string) => request<Asset>(`/assets/${id}`, { token }),
  // If-Match: the server refuses (412) to overwrite a change made since `asset` was read.
  update: (token: string, asset: Pick<Asset, "id" | "entity_tag">, metadata: Record<string, unknown>) =>
    request<Asset>(`/assets/${asset.id}`, { method: "PATCH", token, body: { metadata }, headers: { "If-Match": asset.entity_tag } }),
  setVisibility: (token: string, asset: Pick<Asset, "id" | "entity_tag">, visibility: AssetVisibility) =>
    request<Asset>(`/assets/${asset.id}`, { method: "PATCH", token, body: { visibility }, headers: { "If-Match": asset.entity_tag } }),
  remove: (token: string, id: string) => request<void>(`/assets/${id}`, { method: "DELETE", token }),
  statistics: (token: string) => request<AssetStatistics>("/asset-statistics", { token }),
  preview: (token: string, id: string) => request<PreviewResponse>(`/assets/${id}/preview`, { token }),
  delivery: (token: string, id: string) => request<DeliveryResponse>(`/assets/${id}/download`, { token }),
  reprocess: (token: string, sourceAssetId: string, parameters: Record<string, unknown> = {}) =>
    request<PipelineExecution>("/pipeline-executions", {
      method: "POST",
      token,
      body: { source_asset_id: sourceAssetId, ...parameters },
    }),
};

/**
 * Download using the server's delivery decision: CDN/presigned URLs go straight
 * to storage (no API bandwidth); proxy mode streams through the API with auth.
 */
export async function downloadAsset(assetId: string, filename: string, token: string): Promise<void> {
  const delivery = await assetsApi.delivery(token, assetId);
  if (delivery.delivery_mode !== "proxy") {
    window.open(delivery.url, "_blank", "noopener,noreferrer");
    return;
  }
  const response = await fetch(delivery.url, { headers: { Authorization: `Bearer ${token}` } });
  if (!response.ok) throw new ApiError(response.status, { detail: "Unable to download asset" });
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}
