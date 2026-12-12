/**
 * Pure lineage view-model: grouping, labels and graph layout.
 * Kept free of React so it can be unit-tested and reused by other views.
 */
import type { Asset, LineageEdge, LineageGraph } from "@/entities";
import { pretty } from "@/shared/lib/format";

export type ViewMode = "story" | "tree" | "graph";
export type DisplayMode = "assets" | "groups";
export type Direction = "upstream" | "downstream";

export interface PositionedNode {
  id: string;
  asset: Asset;
  x: number;
  y: number;
  depth: number;
  count: number;
  memberIds: string[];
}

export interface DisplayEdge extends LineageEdge {
  displaySourceId: string;
  displayTargetId: string;
}

export interface AssetGroup {
  key: string;
  title: string;
  description: string;
  assets: Asset[];
}

export function directNeighbours(graph: LineageGraph | null, direction: Direction): Asset[] {
  if (!graph) return [];
  const ids = new Set<string>();
  for (const edge of graph.edges) {
    if (direction === "upstream" && edge.target_asset_id === graph.focus_asset_id) ids.add(edge.source_asset_id);
    if (direction === "downstream" && edge.source_asset_id === graph.focus_asset_id) ids.add(edge.target_asset_id);
  }
  return graph.nodes.filter((node) => ids.has(node.id));
}

export function groupAssets(assets: Asset[], graph: LineageGraph | null): AssetGroup[] {
  const groups = new Map<string, AssetGroup>();
  for (const asset of assets) {
    const info = assetGroupInfo(asset, graph);
    const current = groups.get(info.key);
    if (current) current.assets.push(asset);
    else groups.set(info.key, { ...info, assets: [asset] });
  }
  return [...groups.values()].sort((a, b) => groupOrder(a.key) - groupOrder(b.key) || a.title.localeCompare(b.title));
}

export function buildStoryStages(graph: LineageGraph | null) {
  if (!graph) return [];
  const stageMap = new Map<string, { key: string; title: string; description: string; assets: Asset[] }>();
  for (const asset of graph.nodes) {
    if (asset.id === graph.focus_asset_id) continue;
    const info = assetGroupInfo(asset, graph);
    const existing = stageMap.get(info.key);
    if (existing) existing.assets.push(asset);
    else stageMap.set(info.key, { ...info, assets: [asset] });
  }
  return [...stageMap.values()]
    .sort((a, b) => groupOrder(a.key) - groupOrder(b.key))
    .map((stage) => ({ ...stage, count: stage.assets.length }));
}

export function assetGroupInfo(asset: Asset, graph: LineageGraph | null): Omit<AssetGroup, "assets"> {
  const label = assetLabel(asset, graph);
  if (asset.asset_type === "raw_video" || asset.asset_type === "raw_image") return { key: "source_media", title: "Source media", description: "Original uploaded or registered inputs" };
  if (asset.asset_type === "processed_clip") return { key: "processed_media", title: "Processed media", description: "Browser-ready or optimized video outputs" };
  if (asset.asset_type === "extracted_frame") return { key: "frames", title: "Extracted frames", description: "Frames decoded from source video" };
  if (asset.asset_type === "crop" || asset.asset_type === "thumbnail" || asset.asset_type === "annotated_image") return { key: "preview_media", title: "Preview media", description: "Crops, thumbnails, and annotated images" };
  if (label === "Media metadata report") return { key: "reports", title: "Reports", description: "Machine-readable technical metadata" };
  if (label === "Contact sheet" || label === "Video timeline") return { key: "visual_summaries", title: "Visual summaries", description: "Human-readable overviews built from sampled frames" };
  if (asset.asset_type === "derived_visualization") return { key: "visual_summaries", title: "Visual summaries", description: "Generated summaries and diagnostic views" };
  return { key: "other", title: "Other derived assets", description: "Additional registered pipeline outputs" };
}

export function groupOrder(key: string): number {
  return ({ source_media: 0, processed_media: 1, frames: 2, preview_media: 3, visual_summaries: 4, reports: 5, other: 6 } as Record<string, number>)[key] ?? 99;
}

export function assetLabel(asset: Asset, graph: LineageGraph | null): string {
  const metadata = asset.metadata ?? {};
  if (asset.asset_type === "derived_visualization") {
    if (metadata.report_type === "ffprobe") return "Media metadata report";
    if (metadata.visualization_type === "media_timeline") return "Video timeline";
    const incoming = graph?.edges.find((edge) => edge.target_asset_id === asset.id);
    if (incoming?.transformation_type === "compose_contact_sheet") return "Contact sheet";
    if (incoming?.transformation_type === "render_timeline") return "Video timeline";
    if (incoming?.transformation_type === "extract_metadata") return "Media metadata report";
    if (asset.filename.includes("contact-sheet")) return "Contact sheet";
    if (asset.filename.includes("timeline")) return "Video timeline";
    if (asset.media_type === "application/json") return "Metadata report";
    return "Derived visualization";
  }
  return pretty(asset.asset_type);
}

export function transformationLabel(value: string): string {
  return ({
    extract_metadata: "Extract media metadata",
    extract_frames: "Extract video frames",
    compose_contact_sheet: "Compose contact sheet",
    render_timeline: "Render video timeline",
    resize: "Resize image",
    crop: "Crop image",
    annotate: "Annotate image",
    transcode: "Transcode video",
  } as Record<string, string>)[value] ?? pretty(value);
}

export function transformationDescription(value: string): string {
  return ({
    extract_metadata: "FFprobe reads technical media properties and stores them as a JSON report.",
    extract_frames: "FFmpeg decodes frames according to the selected extraction policy.",
    compose_contact_sheet: "Pillow resizes and arranges representative frames into a labeled grid.",
    render_timeline: "Pillow plots representative frame timestamps across the full video duration.",
    resize: "A source image is resized using the recorded dimensions and algorithm.",
    crop: "A rectangular region is cut from the source image.",
    annotate: "Recorded labels or overlays are drawn onto the source image.",
    transcode: "FFmpeg creates a browser-compatible or optimized video copy.",
  } as Record<string, string>)[value] ?? "This edge records the exact operation that produced the downstream asset.";
}

export function buildLayout(graph: LineageGraph, mode: DisplayMode) {
  // The server returns each node's signed distance from the focus (closure table
  // min_depth); fall back to a local walk only for nodes without it.
  const needsWalk = graph.nodes.some((node) => typeof node.depth !== "number");
  const walked = needsWalk ? calculateDepths(graph) : null;
  const rawNodes = graph.nodes.map((asset) => ({
    asset: asset as Asset,
    depth: typeof asset.depth === "number" ? asset.depth : walked?.get(asset.id) ?? 0,
  }));
  const groups = new Map<string, { asset: Asset; depth: number; members: Asset[] }>();
  for (const item of rawNodes) {
    const key = mode === "groups" && item.asset.id !== graph.focus_asset_id
      ? `group:${item.depth}:${assetGroupInfo(item.asset, graph).key}`
      : item.asset.id;
    const existing = groups.get(key);
    if (existing) existing.members.push(item.asset);
    else groups.set(key, { asset: item.asset, depth: item.depth, members: [item.asset] });
  }

  const grouped = [...groups.entries()];
  const minDepth = Math.min(...grouped.map(([, item]) => item.depth), 0);
  const columns = new Map<number, Array<[string, { asset: Asset; depth: number; members: Asset[] }]>>();
  for (const item of grouped) {
    const column = columns.get(item[1].depth) ?? [];
    column.push(item);
    columns.set(item[1].depth, column);
  }

  const nodes: PositionedNode[] = [];
  for (const [depth, column] of [...columns.entries()].sort(([a], [b]) => a - b)) {
    column.sort((a, b) => assetGroupInfo(a[1].asset, graph).key.localeCompare(assetGroupInfo(b[1].asset, graph).key) || a[1].asset.filename.localeCompare(b[1].asset.filename));
    column.forEach(([id, item], index) => {
      nodes.push({
        id,
        asset: item.asset,
        depth,
        count: item.members.length,
        memberIds: item.members.map((member) => member.id),
        x: 35 + (depth - minDepth) * 300,
        y: 45 + index * 125,
      });
    });
  }

  const groupForAsset = new Map<string, string>();
  for (const node of nodes) for (const memberId of node.memberIds) groupForAsset.set(memberId, node.id);
  const edgeMap = new Map<string, DisplayEdge>();
  for (const edge of graph.edges) {
    const displaySourceId = groupForAsset.get(edge.source_asset_id);
    const displayTargetId = groupForAsset.get(edge.target_asset_id);
    if (!displaySourceId || !displayTargetId || displaySourceId === displayTargetId) continue;
    const key = `${displaySourceId}->${displayTargetId}`;
    if (!edgeMap.has(key)) edgeMap.set(key, { ...edge, displaySourceId, displayTargetId });
  }

  const byId = new Map(nodes.map((node) => [node.id, node]));
  const maxColumnLength = Math.max(...[...columns.values()].map((items) => items.length), 1);
  return {
    nodes,
    edges: [...edgeMap.values()],
    byId,
    width: Math.max(820, (Math.max(...grouped.map(([, item]) => item.depth), 0) - minDepth + 1) * 300 + 60),
    height: Math.max(430, maxColumnLength * 125 + 90),
  };
}

export function calculateDepths(graph: LineageGraph): Map<string, number> {
  const depths = new Map<string, number>([[graph.focus_asset_id, 0]]);
  for (let pass = 0; pass < graph.nodes.length + 2; pass += 1) {
    let changed = false;
    for (const edge of graph.edges) {
      const source = depths.get(edge.source_asset_id);
      const target = depths.get(edge.target_asset_id);
      if (target !== undefined && source === undefined) {
        depths.set(edge.source_asset_id, target - 1);
        changed = true;
      }
      if (source !== undefined && target === undefined) {
        depths.set(edge.target_asset_id, source + 1);
        changed = true;
      }
    }
    if (!changed) break;
  }
  return depths;
}

export function edgePath(source: PositionedNode, target: PositionedNode): string {
  const startX = source.x + 220;
  const startY = source.y + 46;
  const endX = target.x;
  const endY = target.y + 46;
  const bend = Math.max(45, Math.abs(endX - startX) * .45);
  return `M ${startX} ${startY} C ${startX + bend} ${startY}, ${endX - bend} ${endY}, ${endX} ${endY}`;
}
