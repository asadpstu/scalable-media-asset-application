import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { ArrowDownToLine, ArrowUpToLine, ChevronRight, Search } from "lucide-react";
import type { LineageGraph } from "@/entities";
import { humanize } from "@/shared/lib/format";
import { Card, EmptyState, Input, StatusBadge } from "@/shared/ui";
import { buildTree, filterTree, flatten, type FlatItem, type TreeDirection, type TreeItem } from "./treeModel";

/**
 * Keyboard-first lineage (WAI-ARIA tree view): ↑/↓ move, → expands or enters,
 * ← collapses or goes to the parent, Home/End jump, Enter opens the asset's lineage,
 * * expands every sibling. Search filters to matches and the paths that lead to them.
 */
export function LineageTree({ graph, onFocus }: { graph: LineageGraph; onFocus: (id: string) => void }) {
  const [query, setQuery] = useState("");
  const ancestors = useMemo(() => buildTree(graph, "ancestors"), [graph]);
  const descendants = useMemo(() => buildTree(graph, "descendants"), [graph]);
  const up = useMemo(() => filterTree(ancestors, query), [ancestors, query]);
  const down = useMemo(() => filterTree(descendants, query), [descendants, query]);
  const hits = up.hits + down.hits;

  return (
    <Card flush>
      <div className="card__body lineage-tree__search">
        <Input
          icon={Search}
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          onClear={() => setQuery("")}
          placeholder="Search by file name, type, transformation or ID"
          aria-label="Search lineage"
          maxLength={200}
        />
        <span className="muted text-sm" aria-live="polite">
          {query.trim() ? (hits ? `${hits} ${hits === 1 ? "match" : "matches"}` : "No matches") : ""}
        </span>
      </div>
      <div className="lineage-tree__columns">
        <TreeSection
          title="Made from"
          icon={<ArrowUpToLine size={16} aria-hidden />}
          direction="ancestors"
          items={up.items}
          forced={up.expand}
          empty={query.trim() ? "No matching ancestors." : "This is an original upload: nothing upstream."}
          onFocus={onFocus}
        />
        <TreeSection
          title="Produced from it"
          icon={<ArrowDownToLine size={16} aria-hidden />}
          direction="descendants"
          items={down.items}
          forced={down.expand}
          empty={query.trim() ? "No matching outputs." : "Nothing has been produced from this asset yet."}
          onFocus={onFocus}
        />
      </div>
      {graph.truncated && <p className="muted text-sm lineage-tree__note">The graph is larger than the loaded depth; open an asset to explore further from it.</p>}
    </Card>
  );
}

function TreeSection({
  title,
  icon,
  direction,
  items,
  forced,
  empty,
  onFocus,
}: {
  title: string;
  icon: JSX.Element;
  direction: TreeDirection;
  items: TreeItem[];
  forced: Set<string>;
  empty: string;
  onFocus: (id: string) => void;
}) {
  // first level open by default; search opens every path to a match
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set(items.map((item) => item.key)));
  const [active, setActive] = useState<string | null>(null);
  const refs = useRef(new Map<string, HTMLLIElement>());
  const labelId = `lineage-tree-${direction}`;

  useEffect(() => {
    if (forced.size) setExpanded((current) => new Set([...current, ...forced]));
  }, [forced]);

  const rows = flatten(items, expanded);
  const current = rows.find((row) => row.item.key === active) ?? rows[0];

  const move = (row: FlatItem | undefined) => {
    if (!row) return;
    setActive(row.item.key);
    refs.current.get(row.item.key)?.focus();
  };

  const toggle = (key: string, open?: boolean) =>
    setExpanded((value) => {
      const next = new Set(value);
      if (open ?? !next.has(key)) next.add(key);
      else next.delete(key);
      return next;
    });

  const onKey = (event: KeyboardEvent, row: FlatItem) => {
    const index = rows.indexOf(row);
    const isOpen = expanded.has(row.item.key);
    switch (event.key) {
      case "ArrowDown":
        move(rows[index + 1]);
        break;
      case "ArrowUp":
        move(rows[index - 1]);
        break;
      case "Home":
        move(rows[0]);
        break;
      case "End":
        move(rows[rows.length - 1]);
        break;
      case "ArrowRight":
        if (row.expandable && !isOpen) toggle(row.item.key, true);
        else if (row.expandable) move(rows[index + 1]);
        break;
      case "ArrowLeft":
        if (row.expandable && isOpen) toggle(row.item.key, false);
        else move(rows.find((candidate) => candidate.item.key === row.parentKey));
        break;
      case "Enter":
        onFocus(row.item.node.id);
        break;
      case "*":
        setExpanded((value) => new Set([...value, ...rows.filter((r) => r.parentKey === row.parentKey && r.expandable).map((r) => r.item.key)]));
        break;
      default:
        return;
    }
    event.preventDefault();
    event.stopPropagation();
  };

  return (
    <section className="lineage-tree" aria-labelledby={labelId}>
      <h3 className="lineage-tree__title" id={labelId}>{icon} {title}</h3>
      {!rows.length ? (
        <EmptyState title={empty} />
      ) : (
        <ul role="tree" aria-labelledby={labelId} className="lineage-tree__list">
          {rows.map((row) => {
            const { item } = row;
            const open = expanded.has(item.key);
            return (
              <li
                key={item.key}
                ref={(node) => {
                  if (node) refs.current.set(item.key, node);
                  else refs.current.delete(item.key);
                }}
                role="treeitem"
                aria-level={row.level}
                aria-setsize={row.setSize}
                aria-posinset={row.posInSet}
                aria-expanded={row.expandable ? open : undefined}
                aria-selected={current?.item.key === item.key}
                tabIndex={current?.item.key === item.key ? 0 : -1}
                className="lineage-tree__item"
                style={{ paddingLeft: `calc(${row.level - 1} * var(--space-5) + var(--space-2))` }}
                onKeyDown={(event) => onKey(event, row)}
                onFocus={() => setActive(item.key)}
                onClick={(event) => {
                  event.stopPropagation();
                  setActive(item.key);
                  if (row.expandable) toggle(item.key);
                }}
                onDoubleClick={() => onFocus(item.node.id)}
              >
                <span className="lineage-tree__twisty" aria-hidden data-open={open || undefined} data-leaf={!row.expandable || undefined}>
                  <ChevronRight size={14} />
                </span>
                <span className="lineage-tree__label">
                  <span className="truncate" title={item.node.filename}>{item.node.filename}</span>
                  <span className="muted text-sm truncate">
                    {humanize(item.node.asset_type)} · {direction === "descendants" ? "via" : "by"} {humanize(item.via.transformation_type)}
                  </span>
                </span>
                <StatusBadge status={item.node.status} />
                <button
                  type="button"
                  className="lineage-tree__open"
                  tabIndex={-1}
                  onClick={(event) => {
                    event.stopPropagation();
                    onFocus(item.node.id);
                  }}
                >
                  Explore<span className="sr-only"> lineage of {item.node.filename}</span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
