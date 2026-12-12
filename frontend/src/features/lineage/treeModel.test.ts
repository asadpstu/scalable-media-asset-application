import { describe, expect, it } from "vitest";
import type { LineageEdge, LineageGraph, LineageNode } from "@/entities";
import { buildTree, countItems, filterTree, flatten } from "./treeModel";

const node = (id: string, filename: string, depth = 0, asset_type = "raw_video") => ({ id, filename, depth, asset_type }) as LineageNode;
const edge = (source: string, target: string, type = "extract_frames") =>
  ({ transformation_id: `${source}-${target}`, source_asset_id: source, target_asset_id: target, transformation_type: type, transformation_version: "1", parameters: {} }) as LineageEdge;

// raw -> clip -> frame ; raw -> frame (diamond) ; origin -> raw ; a cycle guard x <-> y
const graph: LineageGraph = {
  focus_asset_id: "raw",
  direction: "both",
  truncated: false,
  max_depth: 4,
  nodes: [node("origin", "origin.mov", -1), node("raw", "raw.mp4"), node("clip", "clip.mp4", 1, "training_clip"), node("frame", "frame-0001.jpg", 2, "annotated_image")],
  edges: [edge("origin", "raw", "transcode"), edge("raw", "clip", "create_clip"), edge("clip", "frame"), edge("raw", "frame")],
};

describe("lineage tree", () => {
  it("builds descendants with one item per path through a diamond", () => {
    const tree = buildTree(graph, "descendants");
    expect(tree.map((item) => item.node.id)).toEqual(["clip", "frame"]);
    expect(tree[0].children.map((item) => item.key)).toEqual(["raw/clip/frame"]);
    expect(countItems(tree)).toBe(3);
  });

  it("builds ancestors upward and ignores cycles", () => {
    const cyclic: LineageGraph = { ...graph, edges: [...graph.edges, edge("raw", "origin")] };
    const tree = buildTree(cyclic, "ancestors");
    expect(tree.map((item) => item.node.id)).toEqual(["origin"]);
    expect(tree[0].via.transformation_type).toBe("transcode");
  });

  it("flattens only expanded branches with ARIA positions", () => {
    const tree = buildTree(graph, "descendants");
    const collapsed = flatten(tree, new Set());
    expect(collapsed.map((row) => [row.item.node.id, row.level, row.posInSet, row.setSize, row.expandable])).toEqual([
      ["clip", 1, 1, 2, true],
      ["frame", 1, 2, 2, false],
    ]);
    const open = flatten(tree, new Set(["raw/clip"]));
    expect(open.map((row) => [row.item.key, row.level, row.parentKey])).toEqual([
      ["raw/clip", 1, null],
      ["raw/clip/frame", 2, "raw/clip"],
      ["raw/frame", 1, null],
    ]);
  });

  it("search keeps matches with their path and expands it", () => {
    const tree = buildTree(graph, "descendants");
    const result = filterTree(tree, "frame-0001");
    expect(result.hits).toBe(2);
    expect(result.expand.has("raw/clip")).toBe(true);
    expect(filterTree(tree, "nothing-here").items).toEqual([]);
    expect(filterTree(tree, "  ").items).toBe(tree);
  });
});
