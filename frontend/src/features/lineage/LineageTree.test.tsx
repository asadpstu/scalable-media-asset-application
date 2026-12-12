// @vitest-environment jsdom
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { LineageEdge, LineageGraph, LineageNode } from "@/entities";
import { asset } from "@/test/harness";
import { LineageTree } from "./LineageTree";

const n = (filename: string, depth: number, asset_type = "raw_video") => ({ ...asset({ filename, asset_type }), depth }) as LineageNode;
const e = (source: LineageNode, target: LineageNode, transformation_type: string) =>
  ({ transformation_id: `${source.id}>${target.id}`, source_asset_id: source.id, target_asset_id: target.id, transformation_type, transformation_version: "1", parameters: {} }) as LineageEdge;

const origin = n("origin.mov", -1);
const raw = n("raw.mp4", 0);
const clip = n("clip.mp4", 1, "training_clip");
const frame = n("frame-0001.jpg", 2, "annotated_image");
const thumb = n("thumb.jpg", 1, "annotated_image");
const graph: LineageGraph = {
  focus_asset_id: raw.id,
  direction: "both",
  truncated: false,
  max_depth: 4,
  nodes: [origin, raw, clip, frame, thumb],
  edges: [e(origin, raw, "transcode"), e(raw, clip, "create_clip"), e(clip, frame, "extract_frames"), e(raw, thumb, "thumbnail")],
};

describe("lineage tree view", () => {
  it("exposes two labelled ARIA trees with levels and positions", () => {
    render(<LineageTree graph={graph} onFocus={vi.fn()} />);
    const up = screen.getByRole("tree", { name: /Made from/ });
    const down = screen.getByRole("tree", { name: /Produced from it/ });
    expect(within(up).getAllByRole("treeitem")).toHaveLength(1);
    const clipItem = within(down).getByRole("treeitem", { name: /clip\.mp4/ });
    expect(clipItem).toHaveAttribute("aria-level", "1");
    expect(clipItem).toHaveAttribute("aria-setsize", "2");
    expect(clipItem).toHaveAttribute("aria-expanded", "true"); // the first level opens by default
    expect(within(down).getByRole("treeitem", { name: /thumb\.jpg/ })).not.toHaveAttribute("aria-expanded");
  });

  it("supports the tree keyboard model with a single tab stop", async () => {
    const user = userEvent.setup();
    const onFocus = vi.fn();
    render(<LineageTree graph={graph} onFocus={onFocus} />);
    const down = screen.getByRole("tree", { name: /Produced from it/ });
    const tabbable = within(down).getAllByRole("treeitem").filter((item) => item.tabIndex === 0);
    expect(tabbable).toHaveLength(1);
    tabbable[0].focus();
    const clipItem = within(down).getByRole("treeitem", { name: /clip\.mp4/ });
    await user.keyboard("{ArrowLeft}");
    expect(clipItem).toHaveAttribute("aria-expanded", "false");
    expect(within(down).queryByRole("treeitem", { name: /frame-0001/ })).not.toBeInTheDocument();
    await user.keyboard("{ArrowRight}");
    expect(clipItem).toHaveAttribute("aria-expanded", "true");
    await user.keyboard("{ArrowRight}");
    expect(within(down).getByRole("treeitem", { name: /frame-0001/ })).toHaveFocus();
    expect(within(down).getByRole("treeitem", { name: /frame-0001/ })).toHaveAttribute("aria-level", "2");
    await user.keyboard("{ArrowLeft}");
    expect(within(down).getByRole("treeitem", { name: /clip\.mp4/ })).toHaveFocus();
    await user.keyboard("{End}");
    expect(within(down).getByRole("treeitem", { name: /thumb\.jpg/ })).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(onFocus).toHaveBeenCalledWith(thumb.id);
  });

  it("search filters to matches, opens their path and announces the count", async () => {
    const user = userEvent.setup();
    render(<LineageTree graph={graph} onFocus={vi.fn()} />);
    await user.type(screen.getByRole("textbox", { name: "Search lineage" }), "frame-0001");
    expect(screen.getByText("1 match")).toBeInTheDocument();
    const down = screen.getByRole("tree", { name: /Produced from it/ });
    expect(within(down).getByRole("treeitem", { name: /clip\.mp4/ })).toHaveAttribute("aria-expanded", "true");
    expect(within(down).getByRole("treeitem", { name: /frame-0001/ })).toBeInTheDocument();
    expect(within(down).queryByRole("treeitem", { name: /thumb\.jpg/ })).not.toBeInTheDocument();
    expect(screen.getByText("No matching ancestors.")).toBeInTheDocument();
    await user.clear(screen.getByRole("textbox", { name: "Search lineage" }));
    await user.type(screen.getByRole("textbox", { name: "Search lineage" }), "nothing");
    expect(screen.getByText("No matches")).toBeInTheDocument();
  });
});
