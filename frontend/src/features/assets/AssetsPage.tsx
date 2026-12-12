import { useCallback, useEffect, useMemo, useRef, useState, type UIEvent } from "react";
import { Boxes, Database, LayoutGrid, List, RefreshCw, Search, SlidersHorizontal, Upload, X } from "lucide-react";
import type { PageProps } from "@/entities";
import { isAssetId, type Asset } from "@/entities";
import { errorMessage } from "@/shared/api/client";
import { formatBytes, formatNumber, humanize, plural, relativeTime } from "@/shared/lib/format";
import { Alert, Badge, Button, EmptyState, IconButton, InfoTip, Input, Segmented, Select, SkeletonRows, StatusBadge, useToast } from "@/shared/ui";
import { usePipelineEvents } from "@/entities/pipeline/PipelineEvents";
import { useThrottledEffect } from "@/shared/lib/useAsync";
import { assetsApi } from "@/entities/asset/api";
import { AssetDetails } from "./AssetDetails";
import { AssetPreview } from "@/entities/asset/AssetPreview";
import { parseSearch } from "@/shared/lib/metadata";
import { activeFilterCount, metadataToken, removeToken, EMPTY_FILTERS, filtersFromRoute, type AssetFilters } from "./assetQuery";

const PAGE_SIZE = 60;
type View = "grid" | "list";

interface ResultState {
  items: Asset[];
  total: number | null;
  cursor: string | null;
  backend: string;
  facets: Record<string, Record<string, number>>;
}

const EMPTY_RESULT: ResultState = { items: [], total: null, cursor: null, backend: "", facets: {} };

export function AssetsPage({ token, routeId, navigate }: PageProps) {
  const toast = useToast();
  const [filters, setFilters] = useState<AssetFilters>(() => filtersFromRoute(routeId));
  const [view, setView] = useState<View>("grid");
  const [result, setResult] = useState<ResultState>(EMPTY_RESULT);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<Asset | null>(null);
  const generation = useRef(0);
  const inflight = useRef<AbortController | null>(null);

  const search = useCallback(
    async (cursor: string | null) => {
      const current = ++generation.current;
      const parsed = parseSearch(filters.query);
      inflight.current?.abort(); // a newer query supersedes the old one
      const controller = new AbortController();
      inflight.current = controller;
      if (cursor) setLoadingMore(true);
      else setLoading(true);
      try {
        const response = await assetsApi.search(
          token,
          {
            query: parsed.text || null,
            metadata: parsed.metadata,
            asset_types: filters.assetType ? [filters.assetType] : [],
            statuses: filters.status ? [filters.status] : [],
            page_size: PAGE_SIZE,
            cursor,
            include_total: !cursor, // exact counts cost a scan; only for the first page
          },
          controller.signal,
        );
        if (current !== generation.current) return;
        setResult((previous) => ({
          items: cursor ? [...previous.items, ...response.items] : response.items,
          total: response.total ?? previous.total,
          cursor: response.next_cursor,
          backend: response.search_backend,
          facets: cursor ? previous.facets : response.facets,
        }));
        setError(null);
      } catch (caught) {
        if (current === generation.current && !(caught instanceof DOMException && caught.name === "AbortError")) {
          setError(errorMessage(caught, "Unable to load assets"));
        }
      } finally {
        if (current === generation.current) {
          setLoading(false);
          setLoadingMore(false);
        }
      }
    },
    [filters, token],
  );

  // Debounce typing; filter changes apply immediately.
  useEffect(() => {
    const timer = window.setTimeout(() => void search(null), filters.query ? 280 : 0);
    return () => window.clearTimeout(timer);
  }, [filters, search]);

  // Deep link: #/assets/<uuid> opens that asset.
  useEffect(() => {
    if (!routeId || !isAssetId(routeId)) return;
    if (selected?.id === routeId) return;
    assetsApi
      .get(token, routeId)
      .then(setSelected)
      .catch((caught) => toast.show({ tone: "danger", title: "Asset not found", description: errorMessage(caught, "It may have been deleted.") }));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only when the route changes
  }, [routeId, token]);

  // Live: new assets appear when processing completes.
  const { events } = usePipelineEvents();
  const completions = events.filter((event) => event.type === "pipeline.completed").length;
  useThrottledEffect(() => void search(null), completions, 3000);

  const select = (asset: Asset | null) => {
    setSelected(asset);
    navigate({ page: "assets", id: asset?.id });
  };

  const typeOptions = useMemo(() => {
    const facet = Object.entries(result.facets.asset_type ?? {}).sort((a, b) => b[1] - a[1]);
    if (filters.assetType && !facet.some(([type]) => type === filters.assetType)) facet.unshift([filters.assetType, 0]);
    return [{ value: "", label: "All types" }, ...facet.map(([type, count]) => ({ value: type, label: humanize(type), count }))];
  }, [filters.assetType, result.facets]);

  const statusOptions = useMemo(() => {
    const facet = Object.entries(result.facets.status ?? {}).sort((a, b) => b[1] - a[1]);
    if (filters.status && !facet.some(([status]) => status === filters.status)) facet.unshift([filters.status, 0]);
    return [{ value: "", label: "All statuses" }, ...facet.map(([status, count]) => ({ value: status, label: humanize(status), count }))];
  }, [filters.status, result.facets]);

  const filterCount = activeFilterCount(filters);
  const searchParts = parseSearch(filters.query);
  const shown = result.items.length;
  const total = result.total ?? shown;

  return (
    <>
      <PageHeaderBlock
        total={filterCount ? null : result.total}
        loading={loading}
        onRefresh={() => void search(null)}
        onUpload={() => navigate({ page: "upload" })}
      />

      <div className="card toolbar">
        <Input
          icon={Search}
          className="toolbar__search"
          value={filters.query}
          onChange={(event) => setFilters({ ...filters, query: event.target.value })}
          onClear={() => setFilters({ ...filters, query: "" })}
          placeholder="Search names and metadata, or filter exactly with robot:arm-01"
          aria-label="Search assets"
          maxLength={200}
        />
        <Select aria-label="Filter by type" icon={Boxes} value={filters.assetType} onChange={(assetType) => setFilters({ ...filters, assetType })} options={typeOptions} />
        <Select aria-label="Filter by status" icon={SlidersHorizontal} value={filters.status} onChange={(status) => setFilters({ ...filters, status })} options={statusOptions} />
        <Segmented
          label="Layout"
          value={view}
          onChange={setView}
          options={[
            { value: "grid", label: "Grid", icon: LayoutGrid },
            { value: "list", label: "List", icon: List },
          ]}
        />
      </div>

      <div className="result-bar" aria-live="polite">
        <span className="num">
          {loading ? "Searching…" : (
            <>
              Showing <strong>{formatNumber(shown)}</strong> of <strong>{formatNumber(total)}</strong> {total === 1 ? "asset" : "assets"}
            </>
          )}
        </span>
        {filterCount > 0 && (
          <>
            {searchParts.text && <FilterChip label={`“${searchParts.text}”`} onRemove={() => setFilters({ ...filters, query: Object.entries(searchParts.metadata).map(([key, value]) => metadataToken(key, value)).join(" ") })} />}
            {Object.entries(searchParts.metadata).map(([key, value]) => (
              <FilterChip key={key} label={`${key}: ${String(value)}`} onRemove={() => setFilters({ ...filters, query: removeToken(filters.query, key) })} />
            ))}
            {filters.assetType && <FilterChip label={`Type: ${humanize(filters.assetType)}`} onRemove={() => setFilters({ ...filters, assetType: "" })} />}
            {filters.status && <FilterChip label={`Status: ${humanize(filters.status)}`} onRemove={() => setFilters({ ...filters, status: "" })} />}
            <Button size="sm" variant="ghost" onClick={() => setFilters(EMPTY_FILTERS)}>Clear all</Button>
          </>
        )}
        <span style={{ flex: 1 }} />
        {result.backend && (
          <span className="row muted text-sm" style={{ gap: 4 }}>
            <Database size={14} aria-hidden />
            {result.backend === "opensearch" ? "Full-text search" : "Database search"}
            <InfoTip>
              {result.backend === "opensearch"
                ? "Results come from the search index, updated a few seconds after each change."
                : "The search index is unavailable, so results come straight from the database. Everything still works; text matching is simpler."}
            </InfoTip>
          </span>
        )}
      </div>

      {error && <Alert tone="danger" title="Could not load assets" action={<Button size="sm" onClick={() => void search(null)}>Try again</Button>}>{error}</Alert>}

      {loading && !shown ? (
        <SkeletonRows rows={6} height={view === "grid" ? 120 : 64} />
      ) : !shown && !error ? (
        <div className="card">
          {filterCount ? (
            <EmptyState icon={Search} title="No assets match these filters" action={<Button onClick={() => setFilters(EMPTY_FILTERS)}>Clear filters</Button>}>
              Try a different search term or remove a filter.
            </EmptyState>
          ) : (
            <EmptyState icon={Boxes} title="No assets yet" action={<Button variant="primary" icon={Upload} onClick={() => navigate({ page: "upload" })}>Upload media</Button>}>
              Uploaded files and everything produced from them will appear here.
            </EmptyState>
          )}
        </div>
      ) : (
        <VirtualCollection
          items={result.items}
          view={view}
          token={token}
          loadingMore={loadingMore}
          hasMore={Boolean(result.cursor)}
          onLoadMore={() => result.cursor && !loadingMore && void search(result.cursor)}
          onSelect={select}
          selectedId={selected?.id}
        />
      )}

      {selected && (
        <AssetDetails
          asset={selected}
          token={token}
          onClose={() => select(null)}
          onChanged={(asset) => {
            if (asset) {
              setSelected(asset);
              setResult((current) => ({ ...current, items: current.items.map((item) => (item.id === asset.id ? asset : item)) }));
            } else {
              const removed = selected.id;
              select(null);
              setResult((current) => ({ ...current, items: current.items.filter((item) => item.id !== removed), total: current.total != null ? current.total - 1 : null }));
            }
          }}
          onOpenLineage={(id) => navigate({ page: "lineage", id })}
          onOpenPipeline={(id) => navigate({ page: "pipelines", id })}
          onFilter={(key, value) => {
            select(null);
            setFilters({ ...EMPTY_FILTERS, query: metadataToken(key, value) });
          }}
        />
      )}
    </>
  );
}

function PageHeaderBlock({ total, loading, onRefresh, onUpload }: { total: number | null; loading: boolean; onRefresh: () => void; onUpload: () => void }) {
  return (
    <div className="page-header">
      <div>
        <h1 className="page-header__title">
          Assets
          {total != null && <Badge tone="primary">{formatNumber(total)}</Badge>}
          <InfoTip size={17}>Every uploaded file and every asset derived from one. Select an asset for its details, lineage and actions. Press ⌘K / Ctrl+K and paste an asset ID to jump straight to it.</InfoTip>
        </h1>
        <p className="page-header__desc">Browse, search and manage media in this workspace.</p>
      </div>
      <div className="page-header__actions">
        <IconButton icon={RefreshCw} label="Refresh results" variant="secondary" onClick={onRefresh} disabled={loading} />
        <Button variant="primary" icon={Upload} onClick={onUpload}>Upload media</Button>
      </div>
    </div>
  );
}

function FilterChip({ label, onRemove }: { label: string; onRemove: () => void }) {
  return (
    <span className="chip">
      <span className="truncate">{label}</span>
      <button type="button" onClick={onRemove} aria-label={`Remove filter ${label}`}>
        <X size={13} aria-hidden />
      </button>
    </span>
  );
}

/** Windowed rendering: only visible rows are in the DOM, so 100K+ assets stay smooth. */
function VirtualCollection({
  items,
  view,
  token,
  loadingMore,
  hasMore,
  onLoadMore,
  onSelect,
  selectedId,
}: {
  items: Asset[];
  view: View;
  token: string;
  loadingMore: boolean;
  hasMore: boolean;
  onLoadMore: () => void;
  onSelect: (asset: Asset) => void;
  selectedId?: string;
}) {
  const viewportRef = useRef<HTMLDivElement | null>(null);
  const [scrollTop, setScrollTop] = useState(0);
  const [size, setSize] = useState({ width: 900, height: 640 });

  useEffect(() => {
    const node = viewportRef.current;
    if (!node) return;
    const observer = new ResizeObserver(([entry]) => setSize({ width: entry.contentRect.width, height: entry.contentRect.height }));
    observer.observe(node);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    viewportRef.current?.scrollTo({ top: 0 });
    setScrollTop(0);
  }, [view]);

  const gap = 16;
  const minCard = 230;
  const columns = view === "list" ? 1 : Math.max(1, Math.floor((size.width + gap) / (minCard + gap)));
  const rowHeight = view === "list" ? 72 : 292;
  const rowCount = Math.ceil(items.length / columns);
  const startRow = Math.max(0, Math.floor(scrollTop / rowHeight) - 2);
  const endRow = Math.min(rowCount, Math.ceil((scrollTop + size.height) / rowHeight) + 2);
  const visible = items.slice(startRow * columns, endRow * columns);

  // Also load more when the first page does not fill the viewport.
  useEffect(() => {
    if (hasMore && !loadingMore && rowCount * rowHeight < size.height) onLoadMore();
  }, [hasMore, loadingMore, onLoadMore, rowCount, rowHeight, size.height]);

  const onScroll = (event: UIEvent<HTMLDivElement>) => {
    const node = event.currentTarget;
    setScrollTop(node.scrollTop);
    if (hasMore && !loadingMore && node.scrollHeight - node.scrollTop - node.clientHeight < 600) onLoadMore();
  };

  return (
    <div className="collection" ref={viewportRef} onScroll={onScroll} role="list" aria-label="Assets">
      <div style={{ height: rowCount * rowHeight + 56, position: "relative" }}>
        <div
          className={view === "grid" ? "asset-grid" : "asset-list"}
          style={{ transform: `translateY(${startRow * rowHeight}px)`, gridTemplateColumns: view === "grid" ? `repeat(${columns}, minmax(0, 1fr))` : undefined }}
        >
          {visible.map((asset) =>
            view === "grid" ? (
              <button type="button" role="listitem" key={asset.id} className="asset-card" aria-current={asset.id === selectedId || undefined} onClick={() => onSelect(asset)}>
                <AssetPreview asset={asset} token={token} />
                <span className="asset-card__body">
                  <span className="asset-card__title" title={asset.filename}>{asset.filename}</span>
                  <span className="row" style={{ gap: 6 }}>
                    <StatusBadge status={asset.status} />
                    <span className="muted text-sm">{humanize(asset.asset_type)}</span>
                  </span>
                  <span className="asset-card__meta num">
                    <span>{formatBytes(asset.size_bytes)}</span>
                    <span>{relativeTime(asset.created_at)}</span>
                  </span>
                </span>
              </button>
            ) : (
              <button type="button" role="listitem" key={asset.id} className="asset-row" aria-current={asset.id === selectedId || undefined} onClick={() => onSelect(asset)}>
                <span className="asset-row__thumb"><AssetPreview asset={asset} token={token} /></span>
                <span className="asset-row__name">
                  <span className="truncate" style={{ fontWeight: 560 }} title={asset.filename}>{asset.filename}</span>
                  <span className="muted text-sm truncate">{humanize(asset.asset_type)} · {asset.media_type}</span>
                </span>
                <StatusBadge status={asset.status} />
                <span className="asset-row__size num">{formatBytes(asset.size_bytes)}</span>
                <span className="asset-row__date muted">{relativeTime(asset.created_at)}</span>
              </button>
            ),
          )}
        </div>
        <div className="collection__end" style={{ position: "absolute", bottom: 0, left: 0, right: 0 }}>
          {loadingMore ? <span className="row"><span className="spinner" aria-hidden /> Loading more…</span> : hasMore ? "Scroll for more" : items.length ? `End of results · ${plural(items.length, "asset")}` : ""}
        </div>
      </div>
    </div>
  );
}
