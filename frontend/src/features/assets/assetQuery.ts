/** Asset browser filter state <-> route id ("type:raw_video", "status:failed"). */
import { isAssetId } from "@/entities";
export interface AssetFilters {
  query: string;
  assetType: string;
  status: string;
}

export const EMPTY_FILTERS: AssetFilters = { query: "", assetType: "", status: "" };

export function filtersFromRoute(routeId: string | undefined): AssetFilters {
  if (!routeId || isAssetId(routeId)) return EMPTY_FILTERS;
  const [kind, value] = routeId.split(":");
  if (kind === "type") return { ...EMPTY_FILTERS, assetType: value ?? "" };
  if (kind === "status") return { ...EMPTY_FILTERS, status: value ?? "" };
  return EMPTY_FILTERS;
}

export function activeFilterCount(filters: AssetFilters): number {
  return [filters.query.trim(), filters.assetType, filters.status].filter(Boolean).length;
}

/** The search-box form of one metadata filter, quoted when the value has spaces. */
export function metadataToken(key: string, value: unknown): string {
  const text = String(value);
  return /\s/.test(text) ? `${key}:"${text}"` : `${key}:${text}`;
}

/** Remove one `key:value` filter from the search text, keeping everything else. */
export function removeToken(query: string, key: string): string {
  const escaped = key.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return query.replace(new RegExp(`(^|\\s)${escaped}:(?:"[^"]*"|\\S+)`, "g"), " ").replace(/\s+/g, " ").trim();
}
