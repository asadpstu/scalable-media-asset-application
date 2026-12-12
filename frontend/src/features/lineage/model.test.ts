import type { LineageGraph, LineageNode } from "@/entities";
import { buildLayout, calculateDepths, directNeighbours } from "./model";

const node = (id: string, depth: number, asset_type = "extracted_frame"): LineageNode => ({
  id, depth, asset_type, tenant_id: "t", media_type: "image/jpeg", filename: `${id}.jpg`, bucket: "b", object_key: id,
  object_version: "1", size_bytes: 1, status: "available", visibility: "private", entity_tag: "\"t\"", metadata_schema_version: 1, metadata: {}, created_at: "", updated_at: "",
});
const edge = (source: string, target: string) => ({
  transformation_id: `${source}-${target}`, source_asset_id: source, target_asset_id: target,
  transformation_type: "extract_frames", transformation_version: "1", parameters: {},
});

const graph: LineageGraph = {
  focus_asset_id: "src", direction: "both", truncated: false, max_depth: 4,
  nodes: [node("raw", -1, "raw_video"), node("src", 0, "raw_video"), node("f1", 1), node("f2", 1), node("thumb", 2, "thumbnail")],
  edges: [edge("raw", "src"), edge("src", "f1"), edge("src", "f2"), edge("f1", "thumb")],
};

describe("lineage model", () => {
  it("places nodes in columns by the server's signed depth", () => {
    const layout = buildLayout(graph, "assets");
    const x = Object.fromEntries(layout.nodes.map((n) => [n.id, n.x]));
    expect(x.raw).toBeLessThan(x.src);
    expect(x.f1).toBe(x.f2);
    expect(x.thumb).toBeGreaterThan(x.f1);
  });

  it("groups sibling outputs of the same kind", () => {
    const layout = buildLayout(graph, "groups");
    const frames = layout.nodes.find((n) => n.memberIds.includes("f1"));
    expect(frames?.count).toBe(2);
    expect(layout.edges.every((e) => e.displaySourceId !== e.displayTargetId)).toBe(true);
  });

  it("falls back to walking edges when depth is missing", () => {
    const depths = calculateDepths(graph);
    expect(depths.get("raw")).toBe(-1);
    expect(depths.get("thumb")).toBe(2);
  });

  it("finds direct neighbours in each direction", () => {
    expect(directNeighbours(graph, "upstream").map((a) => a.id)).toEqual(["raw"]);
    expect(directNeighbours(graph, "downstream").map((a) => a.id).sort()).toEqual(["f1", "f2"]);
  });
});
