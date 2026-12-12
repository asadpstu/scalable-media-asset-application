/** Searchable asset combobox (keyboard + screen-reader friendly). */
import { useEffect, useId, useRef, useState } from "react";
import { Search } from "lucide-react";
import type { Asset } from "@/entities";
import { formatBytes, humanize } from "@/shared/lib/format";
import { Input, StatusBadge } from "@/shared/ui";
import { assetsApi } from "@/entities/asset/api";

export function AssetPicker({ token, onSelect, placeholder = "Search assets by name, type or metadata…", autoFocus }: { token: string; onSelect: (asset: Asset) => void; placeholder?: string; autoFocus?: boolean }) {
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<Asset[]>([]);
  const [loading, setLoading] = useState(false);
  const [active, setActive] = useState(0);
  const rootRef = useRef<HTMLDivElement>(null);
  const listId = useId();

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setLoading(true);
    const timer = window.setTimeout(() => {
      assetsApi
        .search(token, { query: query.trim() || null, page_size: 12 }, controller.signal)
        .then((result) => {
          setItems(result.items);
          setActive(0);
        })
        .catch(() => undefined)
        .finally(() => setLoading(false));
    }, 200);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [open, query, token]);

  useEffect(() => {
    if (!open) return;
    const onPointer = (event: PointerEvent) => !rootRef.current?.contains(event.target as Node) && setOpen(false);
    window.addEventListener("pointerdown", onPointer);
    return () => window.removeEventListener("pointerdown", onPointer);
  }, [open]);

  const choose = (asset: Asset) => {
    onSelect(asset);
    setOpen(false);
    setQuery("");
    (document.activeElement as HTMLElement | null)?.blur();
  };

  return (
    <div className="picker" ref={rootRef}>
      <Input
        icon={Search}
        value={query}
        placeholder={placeholder}
        autoFocus={autoFocus}
        role="combobox"
        aria-expanded={open}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={open && items[active] ? `${listId}-${active}` : undefined}
        aria-label="Find an asset"
        onFocus={() => setOpen(true)}
        onChange={(event) => {
          setQuery(event.target.value);
          setOpen(true);
        }}
        onKeyDown={(event) => {
          if (event.key === "ArrowDown") {
            event.preventDefault();
            setOpen(true);
            setActive((index) => Math.min(items.length - 1, index + 1));
          } else if (event.key === "ArrowUp") {
            event.preventDefault();
            setActive((index) => Math.max(0, index - 1));
          } else if (event.key === "Enter" && open && items[active]) {
            event.preventDefault();
            choose(items[active]);
          } else if (event.key === "Escape") {
            setOpen(false);
          }
        }}
        onClear={() => setQuery("")}
      />
      {open && (
        <ul className="picker__list" id={listId} role="listbox" aria-label="Assets">
          {loading && !items.length && <li className="picker__empty">Searching…</li>}
          {!loading && !items.length && <li className="picker__empty">No assets match “{query}”.</li>}
          {items.map((asset, index) => (
            <li
              key={asset.id}
              id={`${listId}-${index}`}
              role="option"
              aria-selected={index === active}
              className="picker__option"
              onMouseMove={() => setActive(index)}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => choose(asset)}
            >
              <span className="picker__name">
                <strong className="truncate">{asset.filename}</strong>
                <span className="muted text-sm truncate">{humanize(asset.asset_type)} · {formatBytes(asset.size_bytes)}</span>
              </span>
              <StatusBadge status={asset.status} />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
