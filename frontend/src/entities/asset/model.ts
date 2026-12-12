// Asset catalog contracts (mirrors backend app/schemas/assets.py).

export type AssetStatus =
  | "uploading"
  | "verifying"
  | "processing"
  | "available"
  | "failed"
  | "deleted";

/** Who may read the bytes: workspace only (default), workspace with audited reads, or anyone (CDN). */
export type AssetVisibility = "private" | "restricted" | "public";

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
  /** Set only when the server hashed the stored bytes itself. */
  checksum_verified_at?: string | null;
  visibility: AssetVisibility;
  etag?: string | null;
  status: AssetStatus | string;
  metadata_schema_version: number;
  metadata: Record<string, unknown>;
  preview_asset_id?: string | null;
  created_at: string;
  updated_at: string;
  /** Revision; sent back as If-Match so concurrent edits are never silently lost. */
  entity_tag: string;
}

export interface SearchResponse {
  items: Asset[];
  next_cursor: string | null;
  /** Present only when `include_total` was requested (counting is expensive at scale). */
  total?: number | null;
  search_backend: "opensearch" | "postgresql";
  facets: Record<string, Record<string, number>>;
}

export interface AssetStatistics {
  total: number;
  total_bytes: number;
  by_status: Record<string, number>;
  by_type: Record<string, number>;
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
  size_bytes: number;
  media_type: string;
  etag?: string | null;
}

export interface AssetSearchRequest {
  query?: string | null;
  asset_types?: string[];
  statuses?: string[];
  media_types?: string[];
  metadata?: Record<string, unknown>;
  created_after?: string | null;
  created_before?: string | null;
  page_size?: number;
  cursor?: string | null;
  include_total?: boolean;
  sort?: AssetSort;
}

/** Result order; a cursor is only valid for the order that produced it. */
export type AssetSort = "newest" | "oldest" | "largest" | "smallest" | "name_asc" | "name_desc";

const ASSET_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Assets are addressed by UUID; anything else in a route is a filter or a typo. */
export function isAssetId(value: string | undefined): boolean {
  return Boolean(value && ASSET_ID.test(value.trim()));
}
