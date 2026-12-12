import { request } from "@/shared/api/client";
import type { LineageAssetPage, LineageDirection, LineageGraph } from "@/entities";

export const lineageApi = {
  graph: (token: string, assetId: string, maxDepth: number, direction: LineageDirection = "both", nodeLimit = 300) =>
    request<LineageGraph>(
      `/assets/${assetId}/lineage?${new URLSearchParams({ max_depth: String(maxDepth), direction, node_limit: String(nodeLimit) })}`,
      { token },
    ),
  page: (token: string, assetId: string, direction: "ancestors" | "descendants", cursor?: string | null, limit = 100) =>
    request<LineageAssetPage>(
      `/assets/${assetId}/${direction}?${new URLSearchParams({ limit: String(limit), ...(cursor ? { cursor } : {}) })}`,
      { token },
    ),
};
