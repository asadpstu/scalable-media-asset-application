/**
 * Lineage as two accessible trees around the focus asset: what it was made from
 * (ancestors) and what was produced from it (descendants). A DAG can reach one
 * asset along several paths; each path is its own tree item, keyed by the path.
 */
import type { LineageEdge, LineageGraph, LineageNode } from "@/entities";

export type TreeDirection = "ancestors" | "descendants";

export interface TreeItem {
  key: string;
  node: LineageNode;
  /** The transformation that links this item to its parent in the tree. */
  via: LineageEdge;
  children: TreeItem[];
}

export interface FlatItem {
  item: TreeItem;
  level: number;
  parentKey: string | null;
  setSize: number;
  posInSet: number;
  expandable: boolean;
}

/** Bound on how many items one tree builds: protects the page on huge, dense graphs. */
export const MAX_TREE_ITEMS = 2000;

export function buildTree(graph: LineageGraph, direction: TreeDirection): TreeItem[] {
  const nodes = new Map(graph.nodes.map((node) => [node.id, node]));
  const next = new Map<string, LineageEdge[]>();
  for (const edge of graph.edges) {
    const from = direction === "descendants" ? edge.source_asset_id : edge.target_asset_id;
    next.set(from, [...(next.get(from) ?? []), edge]);
  }
  let budget = MAX_TREE_ITEMS;
  const grow = (assetId: string, path: string[]): TreeItem[] => {
    const items: TreeItem[] = [];
    for (const edge of next.get(assetId) ?? []) {
      const otherId = direction === "descendants" ? edge.target_asset_id : edge.source_asset_id;
      const node = nodes.get(otherId);
      if (!node || path.includes(otherId) || budget <= 0) continue; // outside the window, a cycle, or over budget
      budget--;
      const key = [...path, otherId].join("/");
      items.push({ key, node, via: edge, children: grow(otherId, [...path, otherId]) });
    }
    return items.sort((a, b) => a.node.filename.localeCompare(b.node.filename));
  };
  return grow(graph.focus_asset_id, [graph.focus_asset_id]);
}

function matches(item: TreeItem, query: string): boolean {
  const q = query.toLowerCase();
  return (
    item.node.filename.toLowerCase().includes(q) ||
    item.node.asset_type.toLowerCase().includes(q) ||
    item.node.id.toLowerCase().startsWith(q) ||
    item.via.transformation_type.toLowerCase().includes(q)
  );
}

/** Keep items that match and the ancestors of a match; report keys to expand so every match shows. */
export function filterTree(items: TreeItem[], query: string): { items: TreeItem[]; expand: Set<string>; hits: number } {
  const expand = new Set<string>();
  let hits = 0;
  if (!query.trim()) return { items, expand, hits };
  const walk = (list: TreeItem[]): TreeItem[] => {
    const kept: TreeItem[] = [];
    for (const item of list) {
      const children = walk(item.children);
      const self = matches(item, query.trim());
      if (self) hits++;
      if (self || children.length) {
        if (children.length) expand.add(item.key);
        kept.push({ ...item, children });
      }
    }
    return kept;
  };
  return { items: walk(items), expand, hits };
}

/** The visible rows in order, with the ARIA position data every treeitem needs. */
export function flatten(items: TreeItem[], expanded: Set<string>, level = 1, parentKey: string | null = null): FlatItem[] {
  const rows: FlatItem[] = [];
  items.forEach((item, index) => {
    rows.push({ item, level, parentKey, setSize: items.length, posInSet: index + 1, expandable: item.children.length > 0 });
    if (item.children.length && expanded.has(item.key)) rows.push(...flatten(item.children, expanded, level + 1, item.key));
  });
  return rows;
}

export function countItems(items: TreeItem[]): number {
  return items.reduce((sum, item) => sum + 1 + countItems(item.children), 0);
}
