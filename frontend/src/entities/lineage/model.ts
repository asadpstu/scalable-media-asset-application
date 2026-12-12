// Lineage contracts (mirrors backend app/schemas/lineage.py).
import type { Asset } from "../asset";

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

/** An asset in a lineage result with its signed distance from the focus (negative = ancestor). */
export interface LineageNode extends Asset {
  depth: number;
}

export type LineageDirection = "both" | "ancestors" | "descendants";

export interface LineageGraph {
  focus_asset_id: string;
  direction: LineageDirection;
  nodes: LineageNode[];
  edges: LineageEdge[];
  truncated: boolean;
  max_depth: number;
  next_cursor?: string | null;
}

export interface LineageAssetPage {
  focus_asset_id: string;
  direction: "ancestors" | "descendants";
  items: LineageNode[];
  next_cursor: string | null;
  max_depth: number;
}
